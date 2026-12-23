"""Pipeline: video source -> transform -> LUT -> virtual camera, plus preview, audio and stats.

The source is the phone (decoded stream, with its mic) or a local source from sources.py (an
image or a PC webcam, no audio). Only one runs at a time.

Threads:
- the PhoneClient thread calls the ClientListener methods below. It only enqueues
  video packets / CONFIG markers into a bounded queue and pushes audio straight to AudioOut.
- one decode thread: decode -> nv12_transform -> vcam.send -> preview, and emits stats
  once per second. When packets pile up (a Wi-Fi burst) it decodes them all but outputs only
  the newest (LATE_PACKETS), instead of dropping the queue and waiting for a keyframe.
- for a local source, one source thread instead of the client and decode threads.

The `on_*` callbacks are plain attributes, called from those worker threads; a UI must
marshal them to its own thread. No Qt dependency here.
"""
from __future__ import annotations

import collections
import logging
import threading
import time
from collections.abc import Callable

import av
import numpy as np

from .audio import MIC_FALLBACK, AudioOut
from .decoder import Decoder
from . import depth, gpu, lens, peaking, voice
from .lut import NV12Tables
from .net import PhoneClient
from .protocol import AudioPacket, VideoPacket
from .sources import SourceError
from .transform import effective_transform, nv12_transform, status_rotation
from .vcam import VirtualCamOutput, VirtualCamOutputs, VirtualCamUnavailable, default_output

log = logging.getLogger("phonecam.pipeline")

# Video packets waiting for the decode thread (CONFIG markers are not counted and never dropped).
# Wi-Fi delivers frames in bursts, so a short backlog is normal: the decode thread catches up by decoding
# every packet but outputting only the newest frames (LATE_PACKETS). Only a backlog this long, where even
# decoding can't keep up, is flushed, which freezes the picture until the next keyframe.
QUEUE_MAX = 30
LATE_PACKETS = 2  # this many packets still waiting: decode this one but skip its output (camera, preview)
PREVIEW_FPS = 30
PREVIEW_MAX_W = 960
STATS_PERIOD = 1.0
AUDIO_DEVICE = "CABLE Input"
_POLL = 0.1  # decode thread wake-up when idle, for stats and stop


def _noop(*_args) -> None:
    pass


def nv12_zoom(buf: np.ndarray, w: int, h: int, crop: tuple[int, int, int, int],
              out: tuple[int, int] | None = None) -> np.ndarray:
    """Cut the (x, y, cw, ch) region out of an NV12 frame and scale it to `out` (default w x h, so the
    virtual camera keeps its size) with swscale bilinear."""
    x, y, cw, ch = crop
    ow, oh = out or (w, h)
    if (x, y, cw, ch) == (0, 0, w, h):
        region = buf
    else:
        region = np.empty((ch * 3 // 2, cw), np.uint8)
        region[:ch] = buf[y:y + ch, x:x + cw]
        region[ch:] = buf[h + y // 2:h + (y + ch) // 2, x:x + cw]
    frame = av.VideoFrame.from_ndarray(region, format="nv12")
    return frame.reformat(width=ow, height=oh, format="nv12", interpolation="BILINEAR").to_ndarray()


def capped_size(w: int, h: int, max_h: int | None) -> tuple[int, int]:
    """w x h scaled down (aspect kept, even sides) so the short side is at most `max_h`
    (720 = 1280x720, or 720x1280 upright); unchanged when it already fits or `max_h` is None."""
    short = min(w, h)
    if not max_h or short <= max_h:
        return w, h
    s = max_h / short
    return max(2, round(w * s / 2) * 2), max(2, round(h * s / 2) * 2)


def unzoom(x: float, y: float, crop: tuple[int, int, int, int] | None, w: int, h: int) -> tuple[float, float]:
    """A point on the zoomed output (0..1) as a point on the unzoomed output (0..1)."""
    if crop is None:
        return x, y
    cx, cy, cw, ch = crop
    return (cx + x * cw) / w, (cy + y * ch) / h


def preview_to_stream(x: float, y: float, mirror: bool, flip: bool, rotate: int) -> tuple[float, float]:
    """Map a normalized point in the displayed (transformed) frame back to the phone's
    stream frame, inverting nv12_transform's mirror -> flip -> clockwise rotate."""
    if rotate == 90:
        x, y = y, 1.0 - x
    elif rotate == 180:
        x, y = 1.0 - x, 1.0 - y
    elif rotate == 270:
        x, y = 1.0 - y, x
    if flip:
        y = 1.0 - y
    if mirror:
        x = 1.0 - x
    return x, y


ASPECTS = [("Full frame", 0.0), ("21:9", 21 / 9), ("2:1", 2.0), ("16:9", 16 / 9), ("4:3", 4 / 3),
           ("1:1", 1.0), ("9:16", 9 / 16)]  # the output's picture shape; bars fill the rest


def letterbox_bars(w: int, h: int, aspect: float | None) -> tuple[str, int, int] | None:
    """Black bars that frame a w x h output to `aspect` (width / height), centred: ("rows", top, height) or
    ("cols", left, width) of the visible part, even numbers; None when no bars are needed."""
    if not aspect or w <= 0 or h <= 0 or abs(aspect - w / h) < 0.01:
        return None
    if aspect > w / h:  # wider than the frame: bars above and below
        vis = max(2, min(h, round(w / aspect / 2) * 2))
        return ("rows", (h - vis) // 4 * 2, vis)
    vis = max(2, min(w, round(h * aspect / 2) * 2))  # narrower: bars left and right
    return ("cols", (w - vis) // 4 * 2, vis)


def paint_bars(buf: np.ndarray, w: int, h: int, bars: tuple[str, int, int]) -> None:
    """Black (limited range: Y 16, UV 128) outside the visible part, in place."""
    kind, start, size = bars
    y, uv = buf[:h], buf[h:]
    if kind == "rows":
        y[:start], y[start + size:] = 16, 16
        uv[:start // 2], uv[(start + size) // 2:] = 128, 128
    else:  # UV bytes pair up with Y columns (U, V for pixels 2k, 2k+1), so the same byte ranges
        y[:, :start], y[:, start + size:] = 16, 16
        uv[:, :start], uv[:, start + size:] = 128, 128


def blend_nv12(old: np.ndarray, new: np.ndarray, t: float) -> np.ndarray:
    """`old` faded into `new` at t (0..1), on the raw NV12 bytes (Y and UV alike)."""
    k = int(round(min(1.0, max(0.0, t)) * 256))
    out = old.astype(np.uint16) * (256 - k)
    out += new.astype(np.uint16) * k
    return (out >> 8).astype(np.uint8)


def ease(t: float) -> float:
    """Smoothstep: slow at both ends."""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


class Pipeline:
    # Smoother changes (ROADMAP §4.6): a new colour table, and a look's effects when the GPU runs them,
    # cross-fade in over FADE_S; Zoom and Pan ease toward the slider exponentially (time constant
    # ZOOM_TAU). Tests set both to 0 (tests/conftest.py) unless they test the easing.
    FADE_S = 0.25
    ZOOM_TAU = 0.08
    LENS_ASYNC = True  # build a new lens map off the video thread (the old one stays until it is ready)

    def __init__(
        self,
        vcam: VirtualCamOutput | VirtualCamOutputs | None = None,
        audio: AudioOut | None = None,
        decoder_factory: Callable[[], Decoder] = Decoder,
    ) -> None:
        self._vcam = vcam if vcam is not None else default_output()
        self._audio = audio if audio is not None else AudioOut(AUDIO_DEVICE)
        self._voice = voice.VoiceWorker(self._sound)  # noise removal for the phone's mic
        self._decoder_factory = decoder_factory
        self._gpu_local = threading.local()  # each worker thread's gpu.GpuEffects (GL contexts are per thread)
        self._gpu_failed = False  # a GL error switches the look effects to the CPU for this session
        self._gpu_used = False  # the last frame's look effects ran on the GPU
        self._zoom = (0.0, 0.0, 0.0)  # Zoom, Pan X, Pan Y on screen now (worker thread), easing to the target
        self._zoom_target = (0.0, 0.0, 0.0)  # Effects card Zoom, Pan X, Pan Y (0..100 / -100..100)
        self._zoom_at = time.monotonic()  # when the zoom last moved
        # A colour or look change fades in: (old colour, old look, start); None = no fade running
        self._fade: tuple | None = None
        self._aspect: float | None = None  # the output's picture shape (set_aspect); None = full frame
        self.output_size: tuple[int, int] | None = None  # (w, h) of the last output frame
        self._max_h: int | None = None  # output quality cap (set_output_max)
        self._lens_target = (0.0, lens.FILL)  # Effects card Lens strength and mode (set_lens)
        self._lens_shown: lens.LensMap | None = None  # the map the last frame used (unlens maps clicks by it)
        self._lens_building: tuple | None = None  # the key a background build is making
        self._depth: tuple = (None, None)  # (depth.DepthEstimator, depth.DepthTables) while Depth is on (set_depth)
        self._depth_shown = ""  # where the model ran ("GPU"/"CPU") for the last frame's map; "" = no map applied

        self.on_preview: Callable[[np.ndarray], None] = _noop
        self.on_stats: Callable[[dict], None] = _noop
        self.on_message: Callable[[str], None] = _noop
        self.on_hello: Callable[[dict], None] = _noop
        self.on_state: Callable[[str], None] = _noop
        # Every CONFIG the phone sends (what it is really streaming), for the controls to mirror.
        self.on_stream_config: Callable[[dict], None] = _noop

        self._client: PhoneClient | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._transform: tuple[bool, bool, int] = (False, False, 0)  # the user's (manual) transform
        self._auto_rotate = True
        self._phone_rotation = 0  # STATUS "rotation": what makes the phone's image upright
        self._colour: NV12Tables | None = None  # LUT + look colour + effects colour, one table (colour.py)
        self._vcam_enabled = True  # the user's "Start/Stop virtual camera"
        self._look = None  # looks.LookProcessor applied after the LUT (None = off)
        self._ascii = None  # ascii_fx.AsciiRenderer after the look, before the bars (None = off)
        self._overlays = None  # overlay.OverlayStack: after every effect, before the bars
        self._over_done = False  # this frame's layers on top were drawn by the GPU chain
        self._peaking: tuple[int, int, int] | None = None  # focus peaking colour on the preview (set_peaking)
        self._source = None  # the running local source (sources.py), if any
        self._recorder = None  # capture.Recorder: output frames (and the phone's mic) while it records
        self._recorder_skip = 0  # bytes of sound the recorder must not get (set_recorder)
        self._photo = None  # a callback(nv12, w, h) waiting for the next output frame (take_photo)

        # queue shared by the reader thread (producer) and the decode thread (consumer)
        self._cond = threading.Condition()
        self._queue: collections.deque[tuple[str, object]] = collections.deque()
        self._queued_packets = 0
        self._waiting_key = False

        self._audio_ok = False
        self._audio_error = ""
        self._audio_mic = MIC_FALLBACK
        self._rx_bytes = 0  # guarded by _cond: added to by the reader, reset by the decode thread
        self._status: dict = {}

    # -- public API (call from one controlling thread, e.g. the UI) ------

    def connect(self, host: str, port: int, code: str = "", *, tokens: dict[bytes, bytes] | None = None,
                allow_old: bool = False, paired: bool = False) -> None:
        """Connect to the phone. `tokens`: the saved phones, F -> token. `code` is for the old, unencrypted protocol,
        which is used only with `allow_old`, and never with a `paired` phone (see PhoneClient)."""
        self.disconnect()
        self._audio_ok = self._audio.start()
        self._audio_error = "" if self._audio_ok else (self._audio.error or "audio output unavailable")
        self._audio_mic = getattr(self._audio, "mic", "") or MIC_FALLBACK
        if not self._audio_ok:
            self._message(self._audio_error)
        with self._cond:
            self._queue.clear()
            self._queued_packets = 0
            self._waiting_key = False
            self._rx_bytes = 0
        self._status = {}
        self._phone_rotation = 0
        self._depth_reset()
        self._stop.clear()
        self._thread = threading.Thread(target=self._decode_loop, name="phonecam-decode", daemon=True)
        self._thread.start()
        self._client = PhoneClient(host, port, self, token_for=dict(tokens or {}).get, code=code,
                                   allow_old=allow_old, paired=paired)
        self._client.start()

    @property
    def phone_f(self) -> bytes | None:
        """The SHA-256 of the connected phone's certificate; None in the old protocol, or without a phone."""
        client = self._client
        return client.phone_f if client is not None else None

    def disconnect(self) -> None:
        """Stop the client, the decode thread and audio, and close the virtual camera.
        Idempotent."""
        had_source = self._source is not None
        client, self._client = self._client, None
        if client is not None:
            client.stop()
        self._voice.stop()
        thread, self._thread = self._thread, None
        if thread is not None:
            self._stop.set()
            with self._cond:
                self._cond.notify_all()
            thread.join(timeout=5.0)
            if thread.is_alive():
                log.warning("worker thread did not stop within 5 s")
            self._audio.stop()
            self._audio_ok = False
            self._vcam.close()
        if had_source:
            self._source = None
            self._call(self.on_state, "stopped")

    def start_source(self, source) -> None:
        """Stream a local source (sources.ImageSource / WebcamSource) instead of the phone.
        States: "streaming" once the first frame is out, "source_failed" if it cannot open or
        stops delivering (with a message), "stopped" on disconnect()."""
        self.disconnect()
        self._status = {}
        self._phone_rotation = 0
        self._source = source
        self._depth_reset()
        self._stop.clear()
        self._thread = threading.Thread(target=self._source_loop, args=(source,), name="phonecam-source",
                                        daemon=True)
        self._thread.start()

    def set_peaking(self, colour: tuple[int, int, int] | None) -> None:
        """Tint the sharpest edges of the preview in `colour` (peaking.py) while the Focus slider moves;
        None = off. The camera output never gets it."""
        self._peaking = colour

    def set_overlays(self, stack) -> None:
        """The overlay.OverlayStack blended on every output frame (None = none). Its layers change under its
        own lock, so the GUI thread edits them while frames flow."""
        self._overlays = stack

    def set_ascii(self, renderer) -> None:
        """The ASCII effect (ascii_fx.AsciiRenderer) after the colour table and the look's effects, before the
        aspect bars; None = off. GPU when there is one, else the CPU."""
        self._ascii = renderer

    def set_look(self, processor) -> None:
        """A look's optical effects (looks.LookProcessor, colour=False) after the colour table; None = off.
        It fades in when the GPU runs the effects; on the CPU (twice the cost while fading) it switches at once."""
        old = self._look
        if processor is not old and self._gpu_used:
            self._start_fade(self._colour, old)
        self._look = processor

    def _start_fade(self, old_colour, old_look) -> None:
        """Fade from (old_colour, old_look), the settings until now, to the ones being set. A change during
        a fade starts again from the previous target (a small jump instead of blending three states)."""
        self._fade = (old_colour, old_look, time.monotonic()) if self.FADE_S > 0 else None

    def set_recorder(self, recorder) -> None:
        """Hand every output frame (what the camera gets) and the phone's mic to `recorder`
        (capture.Recorder, add_frame / add_audio) until set back to None."""
        # Cleaned sound comes voice.DELAY later: its first part was said before the recording began
        self._recorder_skip = 2 * voice.DELAY if recorder is not None and self._voice.active else 0
        self._recorder = recorder

    def set_voice(self, on: bool, strength: float) -> None:
        """Noise removal for the phone's mic (camera output and recordings); `strength` 0..1."""
        self._voice.set(on, strength)

    def take_photo(self, callback: Callable[[np.ndarray, int, int], None]) -> None:
        """Call `callback(nv12 copy, w, h)` with the next output frame, on the worker thread."""
        self._photo = callback

    def _capture(self, out: tuple[np.ndarray, int, int, bool]) -> None:
        """After the camera got the frame: a waiting photo, and the recording."""
        buf, w, h, _ = out
        photo, self._photo = self._photo, None
        if photo is not None:
            try:
                photo(np.array(buf[: h * 3 // 2, :w], copy=True), w, h)
            except Exception:
                log.exception("photo callback failed")
        rec = self._recorder
        if rec is not None:
            rec.add_frame(buf, w, h)

    def set_vcam_enabled(self, on: bool) -> None:
        """Off: nothing is sent to the virtual cameras and they are closed (apps lose the DirectShow camera;
        the Windows camera stays listed and shows "No video"); the preview keeps running."""
        self._vcam_enabled = bool(on)
        if not on:
            self._vcam.close()

    @property
    def vcam_enabled(self) -> bool:
        return self._vcam_enabled

    def send_control(self, cmd: dict) -> bool:
        client = self._client
        return client.send_control(cmd) if client is not None else False

    def set_transform(self, mirror: bool, flip: bool, rotate: int) -> None:
        if rotate not in (0, 90, 180, 270):
            raise ValueError(f"rotate must be 0, 90, 180 or 270, got {rotate}")
        self._transform = (bool(mirror), bool(flip), int(rotate))

    def set_auto_rotate(self, on: bool) -> None:
        """On: the phone's STATUS rotation is added to the manual rotation (see effective_transform)."""
        self._auto_rotate = bool(on)

    def set_output_max(self, max_h: int | None) -> None:
        """Cap the output's short side (720 = 720p) whatever the source size; None = the source size."""
        self._max_h = int(max_h) if max_h else None

    def set_aspect(self, aspect: float | None) -> None:
        """Frame the output to this shape (width / height) with black bars, after every effect so the
        look, vignette and grain never touch the bars; the camera keeps its size. None/0 = full frame."""
        self._aspect = float(aspect) if aspect else None

    def visible(self, x: float, y: float) -> bool:
        """Whether a point (0..1) of the last output frame is in the picture, not on an aspect bar."""
        size = self.output_size
        bars = letterbox_bars(*size, self._aspect) if size else None
        if bars is None:
            return True
        kind, start, n = bars
        v, total = (y, size[1]) if kind == "rows" else (x, size[0])
        return start <= v * total <= start + n

    def set_zoom(self, zoom: float, pan_x: float, pan_y: float) -> None:
        """Effects card Zoom (0..100 = 1x..3x) and Pan X / Pan Y (-100..100); the picture eases there."""
        self._zoom_target = (float(zoom), float(pan_x), float(pan_y))
        if self.ZOOM_TAU <= 0:
            self._zoom = self._zoom_target

    def _step_zoom(self) -> None:
        """Move the zoom on screen toward the target (worker thread, once per frame)."""
        cur, target, now = self._zoom, self._zoom_target, time.monotonic()
        dt, self._zoom_at = now - self._zoom_at, now
        if cur == target:
            return
        k = 1.0 if self.ZOOM_TAU <= 0 else 1.0 - np.exp(-min(dt, 0.1) / self.ZOOM_TAU)
        nxt = tuple(c + (t - c) * k for c, t in zip(cur, target))
        # snap when close: an almost-1x zoom would keep the frame off the one-pass GPU path for good
        self._zoom = target if all(abs(t - n) < 0.3 for n, t in zip(nxt, target)) else nxt

    def zoom_crop(self, w: int, h: int) -> tuple[int, int, int, int] | None:
        """The region of a w x h output frame that Zoom & Pan show now, or None at 1x."""
        from .effects import Adjustments, zoom_crop

        z, px, py = self._zoom
        return zoom_crop(Adjustments(fx_zoom=z, fx_pan_x=px, fx_pan_y=py), w, h) if z else None

    def set_lens(self, strength: float, mode: int) -> None:
        """Effects card Lens: Strength -100..100 (0 = off, negative = pincushion), mode lens.FILL / CIRCLE."""
        self._lens_target = (float(strength), int(mode))

    def _lens_for(self, w: int, h: int) -> lens.LensMap | None:
        """The lens map for a w x h output (worker thread). A new one is built in the background; until it
        is ready the previous map of this size (or none) is used, so the video never waits for it."""
        strength, mode = self._lens_target
        if not lens.is_on(strength) or w % 2 or h % 2 or w < 4 or h < 4:
            self._lens_shown = None
            return None
        vw, vh = lens.visible_size(w, h, self._aspect)
        m = lens.cached(strength, mode, w, h, vw, vh)
        if m is None and not self.LENS_ASYNC:
            m = lens.lens_map(strength, mode, w, h, vw, vh)
        if m is None:
            key = (strength, mode, w, h, vw, vh)
            if self._lens_building != key:
                self._lens_building = key
                cpu = not gpu.available() or self._gpu_failed

                def build() -> None:
                    try:
                        built = lens.lens_map(*key)
                        if cpu:
                            built.cpu_arrays()
                    except Exception:
                        log.exception("lens map failed")
                    finally:
                        if self._lens_building == key:
                            self._lens_building = None

                threading.Thread(target=build, name="phonecam-lens", daemon=True).start()
            old = self._lens_shown
            m = old if old is not None and (old.w, old.h) == (w, h) else None
        self._lens_shown = m
        return m

    def unlens(self, x: float, y: float) -> tuple[float, float] | None:
        """A point (0..1) of the last output frame before the lens; None outside the Circle mode's circle."""
        m = self._lens_shown
        if m is None:
            return x, y
        return lens.source_point(x, y, m.strength, m.mode, m.w, m.h, m.vw, m.vh)

    def set_depth(self, estimator, tables) -> None:
        """Depth (depth.py): the running depth.DepthEstimator and the effect's depth.DepthTables; either None =
        off. Each frame is offered to the estimator and its latest map is applied; the video never waits."""
        self._depth = (estimator, tables) if estimator is not None and tables is not None else (None, None)

    def _depth_reset(self) -> None:
        est = self._depth[0]
        if est is not None:
            est.reset()

    def _depth_pass(self, buf: np.ndarray, w: int, h: int, changed: bool) -> tuple[np.ndarray, bool]:
        """Offer the frame to the depth model, then apply its latest map (after every effect, before the bars)."""
        est, tables = self._depth
        if est is None or w % 2 or h % 2:
            self._depth_shown = ""
            return buf, changed
        est.offer(buf, w, h)
        m = est.latest()
        if m is None:
            self._depth_shown = ""
            return buf, changed
        out = None
        try:
            g = self._gpu()
            if g is not None:
                out = g.depth(buf[:h * 3 // 2, :w], w, h, m.data, tables)
        except Exception as e:
            self._gpu_failed_now(e)
        if out is None:
            out = depth.apply(buf, w, h, m.data, tables)
        self._depth_shown = m.provider
        return out, True

    def set_colour(self, tables: NV12Tables | None) -> None:
        """The output's colour table (colour.ColourBaker: LUT + look colour + effects colour);
        None = no colour pass at all. A new table fades in (FADE_S)."""
        old = self._colour
        if tables is not old:
            self._start_fade(old, self._look)
        self._colour = tables

    def effective_transform(self) -> tuple[bool, bool, int]:
        """(mirror, flip, rotate) applied to the output and inverted by preview_to_stream."""
        return effective_transform(*self._transform, self._phone_rotation, self._auto_rotate)

    # -- ClientListener (reader thread) ----------------------------------
    # on_state and on_hello are the passthrough attributes set in __init__.

    def on_config(self, msg: dict) -> None:
        with self._cond:
            self._queue.append(("cfg", msg))
            self._cond.notify()
        self._call(self.on_stream_config, msg)

    def on_video(self, pkt: VideoPacket) -> None:
        request_key = False
        with self._cond:
            self._rx_bytes += len(pkt.data)
            if self._waiting_key:
                if not pkt.keyframe:
                    return
                self._waiting_key = False
            if self._queued_packets >= QUEUE_MAX:
                kept = [item for item in self._queue if item[0] != "pkt"]
                log.info("decoder behind: dropped %d queued packets", self._queued_packets)
                self._queue = collections.deque(kept)
                self._queued_packets = 0
                if not pkt.keyframe:
                    self._waiting_key = True
                    request_key = True
            if not self._waiting_key:
                self._queue.append(("pkt", pkt))
                self._queued_packets += 1
                self._cond.notify()
        if request_key:
            self.send_control({"cmd": "keyframe"})

    def on_session(self) -> None:
        self._voice.reset()  # no sound from before a dropped connection, and noise removal gets a new try

    def on_audio(self, pkt: AudioPacket) -> None:
        self._voice.push(pkt.pcm)

    def _sound(self, pcm: bytes) -> None:
        """The phone's sound after noise removal (voice.VoiceWorker's sink: quick, never blocks)."""
        if self._audio_ok:
            self._audio.push(pcm)
        rec = self._recorder
        if rec is not None:
            skip = min(self._recorder_skip, len(pcm))
            self._recorder_skip -= skip
            if skip < len(pcm):
                rec.add_audio(pcm[skip:])

    def on_status(self, msg: dict) -> None:
        video_off = msg.get("video") is False
        was_off = self._status.get("video") is False
        self._status = msg
        self._phone_rotation = status_rotation(msg)
        if video_off and not was_off:
            # The phone stopped sending video (its card 02): release the virtual camera on the decode
            # thread instead of leaving apps on a frozen last frame. The next decoded frame reopens it.
            with self._cond:
                self._queue.append(("video_off", None))
                self._cond.notify()

    def on_auth_fail(self, reason: str, retry_after_s: int | None, retrying: bool = False) -> None:
        if reason == "rate_limited":
            wait = f"about {retry_after_s} s" if retry_after_s else "a while"
            if retrying:
                self._message(f"The phone is refusing pairing after too many wrong codes from elsewhere. "
                              f"Reconnecting automatically in {wait}.")
            else:
                self._message(f"The phone is refusing pairing after too many wrong codes. "
                              f"Try again in {wait}.")

    # -- decode thread ----------------------------------------------------

    def _decode_loop(self) -> None:
        try:
            self._decode_frames()
        finally:
            self._gpu_release()

    def _decode_frames(self) -> None:
        decoder = self._decoder_factory()
        decoder_key: tuple | None = None  # (codec, width, height) the decoder is open for
        fps = 30
        frames = skipped = 0  # frames output / decoded but not output (catching up) this stats window
        window_start = time.monotonic()
        next_preview = 0.0
        last_vcam_error = ""
        while not self._stop.is_set():
            item = self._next_item()
            now = time.monotonic()
            if item is not None:
                kind, payload = item
                try:
                    if kind == "cfg":
                        fps, decoder_key = self._configure(decoder, payload, decoder_key)
                    elif kind == "video_off":
                        self._vcam.close()
                    else:
                        decoded = decoder.decode(payload)
                        if self._queued_packets >= LATE_PACKETS:  # behind: decode only, show a newer frame
                            skipped += len(decoded)
                            decoded = []
                        for frame in decoded:
                            out = self._transformed(frame)
                            last_vcam_error = self._send_vcam(out, fps, last_vcam_error)
                            self._capture(out)
                            frames += 1
                            now = time.monotonic()
                            if now >= next_preview:
                                # <= PREVIEW_FPS on average; a little credit absorbs arrival jitter
                                next_preview = max(next_preview + 1.0 / PREVIEW_FPS, now - 0.5 / PREVIEW_FPS)
                                self._preview(frame, out)
                except Exception:
                    log.exception("error processing %s", kind)
            elapsed = now - window_start
            if elapsed >= STATS_PERIOD:
                with self._cond:
                    rx, self._rx_bytes = self._rx_bytes, 0
                if skipped:
                    log.info("decoder catching up: skipped the output of %d frames", skipped)
                self._emit_stats(frames / elapsed, rx * 8 / elapsed / 1e6, decoder.hw, last_vcam_error)
                frames, skipped, window_start = 0, 0, now

    def _source_loop(self, source) -> None:
        try:
            fps = source.open()
        except SourceError as e:
            self._message(str(e))
            self._call(self.on_state, "source_failed")
            return
        except Exception as e:  # a bug or an unexpected driver error: still report it
            log.exception("source open failed")
            self._message(f"{source.name}: {e}")
            self._call(self.on_state, "source_failed")
            return
        try:
            self._run_source(source, fps)
        finally:
            source.close()
            self._gpu_release()

    def _run_source(self, source, fps: int) -> None:
        interval = 1.0 / max(1, fps)
        frames, window_start, next_preview, next_frame = 0, time.monotonic(), 0.0, time.monotonic()
        last_vcam_error = ""
        started = False
        while not self._stop.is_set():
            try:
                frame = source.read()
            except SourceError as e:
                self._message(str(e))
                self._call(self.on_state, "source_failed")
                return
            if frame.format.name != "nv12" or frame.width % 2 or frame.height % 2:
                frame = frame.reformat(width=frame.width // 2 * 2, height=frame.height // 2 * 2, format="nv12",
                                       dst_colorspace="ITU709", dst_color_range="MPEG")
            try:
                out = self._transformed(frame)
                last_vcam_error = self._send_vcam(out, fps, last_vcam_error)
                self._capture(out)
                now = time.monotonic()
                if now >= next_preview:
                    next_preview = max(next_preview + 1.0 / PREVIEW_FPS, now - 0.5 / PREVIEW_FPS)
                    self._preview(frame, out)
            except Exception:
                log.exception("error processing a %s frame", source.name)
            if not started:
                started = True
                self._call(self.on_state, "streaming")
            frames += 1
            now = time.monotonic()
            if now - window_start >= STATS_PERIOD:
                self._emit_stats(frames / (now - window_start), 0.0, False, last_vcam_error)
                frames, window_start = 0, now
            if source.paced:
                next_frame = max(next_frame + interval, now - interval)
                self._stop.wait(max(0.0, next_frame - time.monotonic()))

    def _next_item(self) -> tuple[str, object] | None:
        with self._cond:
            if not self._queue and not self._stop.is_set():
                self._cond.wait(_POLL)
            if not self._queue:
                return None
            item = self._queue.popleft()
            if item[0] == "pkt":
                self._queued_packets -= 1
            return item

    def _configure(self, decoder: Decoder, cfg: dict, current: tuple | None) -> tuple[int, tuple | None]:
        """Apply a CONFIG; returns (fps, decoder key). The decoder is reopened only when the codec
        or the size changes: a CONFIG that restates them (bitrate or fps change, a rejected
        `stream` command, the duplicate CONFIG at connect) keeps decoding without waiting for a
        keyframe. A new encoder always starts with an in-band SPS/PPS keyframe anyway."""
        codec = cfg.get("codec", "h264")
        width, height = int(cfg.get("width", 0)), int(cfg.get("height", 0))
        key = (codec, width, height)
        if key != current:
            try:
                decoder.configure(codec, width, height)
            except ValueError as e:
                self._message(f"cannot decode stream: {e}")
                key = None
        return int(cfg.get("fps", 30)) or 30, key

    def _transformed(self, frame: av.VideoFrame) -> tuple[np.ndarray, int, int, bool]:
        """(nv12 buffer, width, height, changed?) after mirror/flip/rotate, Zoom, the colour table and the
        look's optical effects, with a running colour/look fade blended in, then the aspect bars."""
        buf, w, h, changed = self._faded(frame)
        buf, changed = self._depth_pass(buf, w, h, changed)
        if self._ascii is not None:
            buf, changed = self._ascii_frame(self._ascii, buf, w, h), True
        overlays = self._overlays
        if overlays is not None and overlays.has_over() and not self._over_done:
            # after every effect, never mirrored; before the bars (unless the GPU chain drew them)
            if not changed:  # may still be the decoder's frame: draw on a copy
                buf = buf.copy()
            overlays.apply(buf, w, h)
            changed = True
        bars = letterbox_bars(w, h, self._aspect)
        if bars is not None:
            if not changed:  # may still be the decoder's frame: draw on a copy
                buf = buf.copy()
            paint_bars(buf, w, h, bars)
            changed = True
        return buf, w, h, changed

    def _faded(self, frame: av.VideoFrame) -> tuple[np.ndarray, int, int, bool]:
        self._step_zoom()
        self._over_done = False
        colour, look, fade = self._colour, self._look, self._fade
        if fade is not None:
            t = (time.monotonic() - fade[2]) / self.FADE_S if self.FADE_S > 0 else 1.0
            if t >= 1.0:
                if self._fade is fade:  # unless a new change has just started another fade
                    self._fade = None
                fade = None
        if fade is None:  # the GPU chain may draw the layers on top too, when nothing comes after it
            return self._chain(frame, colour, look, over=self._ascii is None and self._depth[0] is None)
        old_colour, old_look = fade[0], fade[1]
        if old_look is look and look is not None and look.has_effects and not self._gpu_used:
            # only the colour fades and the effects run on the CPU: blend before them, run them once
            new, w, h, _ = self._chain(frame, colour, None)
            old = self._chain(frame, old_colour, None)[0]
            return self._look_effects(look, blend_nv12(old, new, ease(t)), w, h, True), w, h, True
        old = self._chain(frame, old_colour, old_look)[0]
        new, w, h, _ = self._chain(frame, colour, look)  # second, so output_size and _gpu_used are the new state's
        return blend_nv12(old, new, ease(t)), w, h, True

    def _chain(self, frame: av.VideoFrame, colour, look, over: bool = False) -> tuple[np.ndarray, int, int, bool]:
        """The output chain with the given colour table and look (either may be None).

        On the GPU (gpu.py, step 4b) the whole chain is one upload and one readback, unless Zoom or
        the 720p cap needs swscale between the transform and the colour: then the transform and
        the resize stay on the CPU and the GPU does the colour and the effects. Overlay layers under the
        effects are blended after the transform and Zoom (so never mirrored), before the colour table: in
        the GPU job when it runs, else on the CPU. With `over`, the GPU job also draws the layers on top
        (then `_over_done` is set and `_transformed` skips them)."""
        mirror, flip, rotate = self.effective_transform()
        fx = look if look is not None and look.has_effects else None
        w0, h0 = frame.width, frame.height
        tw, th = (h0, w0) if rotate % 180 else (w0, h0)
        crop = self.zoom_crop(tw, th)
        out = capped_size(tw, th, self._max_h)
        lm = self._lens_for(*out)  # after mirror/rotate and Zoom, before the colour table (lens.py)
        under = self._overlays if self._overlays is not None and self._overlays.has_under() else None
        if crop is None and out == (tw, th) and (under is not None or mirror or flip or rotate or colour is not None or fx is not None
                                                 or lm is not None):
            below, above = self._gpu_layers(tw, th, under is not None, over)
            done = self._gpu_chain(frame.to_ndarray(), w0, h0, mirror, flip, rotate, colour, fx, lm,
                                   under=below, over=above)
            if done is not None:
                buf, w, h = done
                self.output_size = (w, h)
                return buf, w, h, True
        buf, w, h = nv12_transform(frame.to_ndarray(), w0, h0, mirror, flip, rotate)
        changed = bool(mirror or flip or rotate)
        if crop is not None or out != (w, h):  # after mirror/rotate, so pan moves the way the picture looks
            buf, changed = nv12_zoom(buf, w, h, crop or (0, 0, w, h), out), True
            w, h = out
        self.output_size = (w, h)
        if under is not None:
            if not changed:  # may still be the decoder's frame: draw on a copy
                buf = buf.copy()
            under.apply(buf, w, h, under=True)
            changed = True
        if colour is not None or fx is not None or lm is not None:
            done = self._gpu_chain(buf, w, h, False, False, 0, colour, fx, lm,
                                   over=self._gpu_layers(w, h, False, over)[1])
            if done is not None:
                return done[0], w, h, True
        self._gpu_used = False  # the CPU from here (the look's effects may still go to the GPU)
        owned = False
        if lm is not None:
            buf, changed, owned = lm.apply(buf), True, True
        if colour is not None and not (w % 2 or h % 2):
            buf, changed, owned = colour.apply(buf, w, h), True, True  # a new buffer of our own
        if look is not None and not (w % 2 or h % 2):
            buf, changed = self._look_effects(look, buf, w, h, owned), True
        return buf, w, h, changed

    def _gpu(self):
        """This thread's GpuEffects, or None when the GPU is off, missing or has failed."""
        if not gpu.available() or self._gpu_failed:
            return None
        g = getattr(self._gpu_local, "effects", None)
        if g is None:
            g = self._gpu_local.effects = gpu.GpuEffects()
        return g

    def _gpu_failed_now(self, e: Exception) -> None:
        log.exception("GPU effects failed; using the CPU from now on")
        self._gpu_failed = True
        self._gpu_used = False
        self._message(f"GPU effects stopped ({e}); using the CPU instead")

    def _gpu_layers(self, w: int, h: int, under: bool, over: bool) -> tuple[list | None, list | None]:
        """The overlay layers the GPU job draws for a w x h output: (under the effects, on top), each None
        when there are none or there is no GPU."""
        stack = self._overlays
        if stack is None or not stack or not gpu.available() or self._gpu_failed:
            return None, None
        return ((stack.prepared(w, h, under=True) or None) if under else None,
                (stack.prepared(w, h) or None) if over and stack.has_over() else None)

    def _gpu_chain(self, buf: np.ndarray, w: int, h: int, mirror: bool, flip: bool, rotate: int,
                   colour, fx, lm=None, under=None, over=None) -> tuple[np.ndarray, int, int] | None:
        """Transform + colour + effects (+ overlay layers) on the GPU; None (use the CPU) when it can't."""
        if w % 2 or h % 2:
            return None
        try:
            g = self._gpu()
            if g is None:
                self._gpu_used = False
                return None
            done = g.process(buf, w, h, mirror, flip, rotate, tables=colour, proc=fx, lens=lm, under=under,
                             over=over)
            self._gpu_used = True
            self._over_done = self._over_done or over is not None
            return done
        except Exception as e:
            self._gpu_failed_now(e)
            return None

    def _look_effects(self, look, buf: np.ndarray, w: int, h: int, owned: bool) -> np.ndarray:
        """The look's optical effects on the GPU when there is one (gpu.py), else on the CPU."""
        if look.has_effects:
            try:
                g = self._gpu()
                if g is not None:
                    out = g.apply(look, buf, w, h)
                    self._gpu_used = True
                    return out
            except Exception as e:
                self._gpu_failed_now(e)
        self._gpu_used = False
        return look.apply(buf, w, h, owned=owned)

    def _ascii_frame(self, renderer, buf: np.ndarray, w: int, h: int) -> np.ndarray:
        try:
            g = self._gpu()
            if g is not None:
                return renderer.apply_gpu(g, buf, w, h)
        except Exception as e:
            self._gpu_failed_now(e)
        return renderer.apply(buf, w, h)

    def _gpu_release(self) -> None:
        """Close this thread's GL context (end of a worker thread)."""
        g = getattr(self._gpu_local, "effects", None)
        if g is not None:
            g.close()
            self._gpu_local.effects = None

    def _send_vcam(self, out: tuple[np.ndarray, int, int, bool], fps: int, last_error: str) -> str:
        """Send to the virtual camera; returns the current error text ("" when fine).
        A message is posted only when the error text changes, so a missing driver is
        reported once rather than every frame."""
        buf, w, h, _ = out
        if not self._vcam_enabled:
            return ""
        try:
            self._vcam.send(buf, w, h, fps)
            if not self._vcam_enabled:  # turned off while this frame was being sent
                self._vcam.close()
        except VirtualCamUnavailable as e:
            text = str(e) or "virtual camera unavailable"
            if text != last_error:
                self._message(f"Virtual camera unavailable: {text}")
            return text
        return ""

    def _preview(self, frame: av.VideoFrame, out: tuple[np.ndarray, int, int, bool]) -> None:
        """RGB preview of what the virtual camera gets, scaled down to <= PREVIEW_MAX_W wide.
        Converted from the transformed NV12 buffer with swscale (the vcam buffer itself is
        never scaled)."""
        buf, w, h, transformed = out
        src = av.VideoFrame.from_ndarray(buf, format="nv12") if transformed else frame
        pw, ph = w, h
        if w > PREVIEW_MAX_W:
            pw, ph = PREVIEW_MAX_W, max(2, round(h * PREVIEW_MAX_W / w / 2) * 2)
        img = src.reformat(width=pw, height=ph, format="rgb24", src_colorspace="ITU709",
                           src_color_range="MPEG").to_ndarray()
        colour = self._peaking
        if colour is not None:
            img = peaking.mark(img, colour)
        self._call(self.on_preview, img)

    def _emit_stats(self, fps: float, mbps: float, hw: bool, vcam_error: str) -> None:
        status = self._status
        phone_video = status.get("video") is not False
        if not self._vcam_enabled:
            vcam = "off"
        elif not phone_video:
            vcam = "no video (phone camera off)"
        elif self._vcam.device:
            vcam = self._vcam.device
        else:
            vcam = f"unavailable: {vcam_error or 'waiting for video'}"
        stats = {
            "fps": round(fps, 1),
            "mbps": round(mbps, 2),
            "hw": bool(hw),
            "gpu": self._gpu_used,
            "vcam": vcam,
            "audio": self._audio_mic if self._audio_ok else self._audio_error,
            # usage timer: Pixe11 is delivering video to the virtual camera / phone audio to VB-Cable
            "camera_active": bool(self._vcam_enabled and phone_video and self._vcam.device and fps > 0),
            "mic_active": bool(self._client is not None and self._audio_ok and status.get("audio") is not False),
        }
        if self._depth_shown:
            stats["depth"] = self._depth_shown  # where the depth model ran for the frames shown now
        stats["voice_problem"] = self._voice.problem
        if self._source is not None:
            stats["source"] = self._source.name
        if status:  # the phone's STATUS: what it sends (its card 02) and its battery
            phone_audio = status.get("audio") is not False
            stats["phone_video"] = phone_video
            stats["phone_audio"] = phone_audio
            if not phone_audio:
                stats["audio"] = "off on the phone"
        for key in ("battery", "charging", "temp_c", "focus_diopters"):
            if key in status:
                stats[key] = status[key]
        self._call(self.on_stats, stats)

    # -- helpers ----------------------------------------------------------

    def _message(self, text: str) -> None:
        log.warning("%s", text)
        self._call(self.on_message, text)

    @staticmethod
    def _call(fn: Callable, *args) -> None:
        try:
            fn(*args)
        except Exception:
            log.exception("pipeline callback raised")
