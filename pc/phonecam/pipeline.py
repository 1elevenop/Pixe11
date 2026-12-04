"""Pipeline: video source -> transform -> LUT -> virtual camera, plus preview, audio and stats.

The source is the phone (decoded stream, with its mic) or a local source from sources.py (an
image or a PC webcam, no audio). Only one runs at a time.

Threads:
- the PhoneClient reader thread calls the ClientListener methods below. It only enqueues
  video packets / CONFIG markers into a bounded queue and pushes audio straight to AudioOut.
- one decode thread: decode -> nv12_transform -> vcam.send -> preview, and emits stats
  once per second.
- for a local source, one source thread instead of the client and decode threads.

The `on_*` callbacks are plain attributes, called from those worker threads; a UI must
marshal them to its own thread. No Qt dependency here.
"""
from __future__ import annotations

import collections
import logging
import math
import threading
import time
from collections.abc import Callable

import av
import numpy as np

from .audio import MIC_FALLBACK, AudioOut
from .decoder import Decoder
from . import gpu
from .lut import NV12Tables
from .net import PhoneClient
from .protocol import AudioPacket, VideoPacket
from .sources import SourceError
from .transform import effective_transform, nv12_transform, status_rotation
from .vcam import VirtualCamOutput, VirtualCamOutputs, VirtualCamUnavailable, default_output

log = logging.getLogger("phonecam.pipeline")

QUEUE_MAX = 4  # video packets (CONFIG markers are not counted and never dropped)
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


FADE_HEAVY_S = 0.012  # a frame that already takes this long to render switches without a crossfade
ZOOM_SNAP = 0.3  # eased Zoom / Pan within this of the target (of 100) land on it


def aspect_layout(w: int, h: int, ratio: float | None) -> tuple[tuple[int, int], tuple[int, int, int, int]]:
    """Letterboxing: the (W, H) output for a w x h picture shown at `ratio` (W/H), and where the
    picture goes in it (x, y, pw, ph), all even. The output keeps the picture's short side; the
    picture is scaled to fit inside, the rest is black bars. None = no bars, the picture itself."""
    if not ratio:
        return (w, h), (0, 0, w, h)
    short = min(w, h)
    cw, ch = (round(short * ratio / 2) * 2, short) if ratio >= 1 else (short, round(short / ratio / 2) * 2)
    cw, ch = max(2, cw), max(2, ch)
    s = min(cw / w, ch / h)
    pw, ph = min(cw, max(2, round(w * s / 2) * 2)), min(ch, max(2, round(h * s / 2) * 2))
    return (cw, ch), ((cw - pw) // 4 * 2, (ch - ph) // 4 * 2, pw, ph)


def nv12_letterbox(buf: np.ndarray, pw: int, ph: int, canvas: tuple[int, int],
                   rect: tuple[int, int, int, int]) -> np.ndarray:
    """The pw x ph NV12 picture pasted into a black canvas (Y 16, U/V 128) at rect's (x, y)."""
    cw, ch = canvas
    x, y = rect[0], rect[1]
    out = np.empty((ch * 3 // 2, cw), np.uint8)
    out[:ch] = 16
    out[ch:] = 128
    out[y:y + ph, x:x + pw] = buf[:ph]
    out[ch + y // 2:ch + (y + ph) // 2, x:x + pw] = buf[ph:ph + ph // 2]
    return out


def nv12_blend(new: np.ndarray, old: np.ndarray, weight: float) -> np.ndarray:
    """new * weight + old * (1 - weight), per byte (Y and U/V alike), in 1/256 steps."""
    k = int(round(min(1.0, max(0.0, weight)) * 256))
    acc = new.astype(np.uint16)
    acc *= k
    tmp = old.astype(np.uint16)
    tmp *= 256 - k
    acc += tmp
    acc += 128
    acc >>= 8
    return acc.astype(np.uint8)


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


class Pipeline:
    def __init__(
        self,
        vcam: VirtualCamOutput | VirtualCamOutputs | None = None,
        audio: AudioOut | None = None,
        decoder_factory: Callable[[], Decoder] = Decoder,
    ) -> None:
        self._vcam = vcam if vcam is not None else default_output()
        self._audio = audio if audio is not None else AudioOut(AUDIO_DEVICE)
        self._decoder_factory = decoder_factory
        self._gpu_local = threading.local()  # each worker thread's gpu.GpuEffects (GL contexts are per thread)
        self._gpu_failed = False  # a GL error switches the look effects to the CPU for this session
        self._gpu_used = False  # the last frame's look effects ran on the GPU
        self._zoom = (0.0, 0.0, 0.0)  # Effects card Zoom, Pan X, Pan Y (-100..100 / 0..100): the target
        self._zoom_cur = (0.0, 0.0, 0.0)  # what is on screen, easing toward _zoom
        self._zoom_t: float | None = None  # clock at the last zoom step
        # Changes ease in over this many seconds (0 = at once): Zoom & Pan glide, a new colour table or
        # effects processor crossfades from the old one. The UI turns it on; tests may step _clock.
        self.fade_s = 0.0
        self._clock = time.monotonic
        self._shown: tuple = (None, None)  # (colour, look) the output is fading to (or showing)
        self._fade_from: tuple | None = None  # (colour, look) it is fading from
        self._fade_t0 = 0.0
        self._fade_key: tuple | None = None  # input size and transform of the last frame (a change ends a fade)
        self._render_s = 0.0  # time one render of the last frame took
        self._aspect: float | None = None  # letterbox ratio (W/H), None = the picture's own shape
        self.canvas: tuple[int, int, tuple[int, int, int, int]] | None = None  # (W, H, picture rect) with bars
        self.output_size: tuple[int, int] | None = None  # (w, h) of the last output picture (bars not counted)
        self._max_h: int | None = None  # output quality cap (set_output_max)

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
        self._source = None  # the running local source (sources.py), if any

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

    def connect(self, host: str, port: int, code: str) -> None:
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
        self._reset_fades()
        self._stop.clear()
        self._thread = threading.Thread(target=self._decode_loop, name="phonecam-decode", daemon=True)
        self._thread.start()
        self._client = PhoneClient(host, port, code, self)
        self._client.start()

    def disconnect(self) -> None:
        """Stop the client, the decode thread and audio, and close the virtual camera.
        Idempotent."""
        had_source = self._source is not None
        client, self._client = self._client, None
        if client is not None:
            client.stop()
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

    def _reset_fades(self) -> None:
        """A new stream starts where the settings are: no glide, no crossfade."""
        self._zoom_cur, self._zoom_t = self._zoom, None
        self._shown, self._fade_from, self._fade_key = (self._colour, self._look), None, None

    def start_source(self, source) -> None:
        """Stream a local source (sources.ImageSource / WebcamSource) instead of the phone.
        States: "streaming" once the first frame is out, "source_failed" if it cannot open or
        stops delivering (with a message), "stopped" on disconnect()."""
        self.disconnect()
        self._status = {}
        self._phone_rotation = 0
        self._source = source
        self._reset_fades()
        self._stop.clear()
        self._thread = threading.Thread(target=self._source_loop, args=(source,), name="phonecam-source",
                                        daemon=True)
        self._thread.start()

    def set_look(self, processor) -> None:
        """A look's optical effects (looks.LookProcessor, colour=False) after the colour table; None = off."""
        self._look = processor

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

    def set_zoom(self, zoom: float, pan_x: float, pan_y: float) -> None:
        """Effects card Zoom (0..100 = 1x..3x) and Pan X / Pan Y (-100..100); glides there over
        fade_s while frames flow."""
        self._zoom = (float(zoom), float(pan_x), float(pan_y))
        if self.fade_s <= 0:
            self._zoom_cur = self._zoom

    def _step_zoom(self, now: float) -> None:
        """Move the on-screen Zoom & Pan toward the target (an exponential glide, ~95 % in fade_s)."""
        last, self._zoom_t = self._zoom_t, now
        if self._zoom_cur == self._zoom:
            return
        if self.fade_s <= 0 or last is None:
            self._zoom_cur = self._zoom
            return
        k = 1.0 - math.exp(-3.0 * max(0.0, now - last) / self.fade_s)
        cur = tuple(c + (t - c) * k for c, t in zip(self._zoom_cur, self._zoom))
        self._zoom_cur = self._zoom if all(abs(t - c) < ZOOM_SNAP for c, t in zip(cur, self._zoom)) else cur

    def zoom_crop(self, w: int, h: int) -> tuple[int, int, int, int] | None:
        """The region of a w x h output frame that Zoom & Pan show now (mid-glide too), or None at 1x."""
        from .effects import Adjustments, zoom_crop

        z, px, py = self._zoom_cur
        return zoom_crop(Adjustments(fx_zoom=z, fx_pan_x=px, fx_pan_y=py), w, h) if z else None

    def set_aspect(self, ratio: float | None) -> None:
        """Letterbox the output to `ratio` (W/H, e.g. 16/9) with black bars; None = the picture's shape."""
        self._aspect = float(ratio) if ratio else None

    def canvas_to_picture(self, x: float, y: float) -> tuple[float, float] | None:
        """A point on the output (0..1, bars included) as a point on the picture (0..1); None on a bar."""
        canvas = self.canvas
        if canvas is None:
            return x, y
        cw, ch, (px, py, pw, ph) = canvas
        u, v = (x * cw - px) / pw, (y * ch - py) / ph
        return (u, v) if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0 else None

    def set_colour(self, tables: NV12Tables | None) -> None:
        """The output's colour table (colour.ColourBaker: LUT + look colour + effects colour);
        None = no colour pass at all."""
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

    def on_audio(self, pkt: AudioPacket) -> None:
        if self._audio_ok:
            self._audio.push(pkt.pcm)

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
        frames = 0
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
                        for frame in decoder.decode(payload):
                            out = self._transformed(frame)
                            last_vcam_error = self._send_vcam(out, fps, last_vcam_error)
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
                self._emit_stats(frames / elapsed, rx * 8 / elapsed / 1e6, decoder.hw, last_vcam_error)
                frames, window_start = 0, now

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
        """(nv12 buffer, width, height, changed?) of the output: _render, crossfaded while a new colour
        table or effects processor eases in, then letterboxed when an aspect ratio is set."""
        now = self._clock()
        self._step_zoom(now)
        mirror, flip, rotate = self.effective_transform()
        key = (frame.width, frame.height, mirror, flip, rotate, self._max_h, self._aspect)
        if key != self._fade_key:  # a new size or shape: no fade across it
            self._fade_key, self._fade_from = key, None
            self._shown = (self._colour, self._look)
        if self._fade_from is not None and now - self._fade_t0 >= self.fade_s:
            self._fade_from = None
        want = (self._colour, self._look)
        if want[0] is not self._shown[0] or want[1] is not self._shown[1]:
            if self.fade_s <= 0 or self._render_s > FADE_HEAVY_S:
                self._shown, self._fade_from = want, None
            elif self._fade_from is None:  # mid-fade, a newer change waits for this fade to end
                self._fade_from, self._shown, self._fade_t0 = self._shown, want, now
        t0 = time.perf_counter()
        buf, w, h, changed = self._render(frame, *self._shown)
        self._render_s = time.perf_counter() - t0
        if self._fade_from is not None:
            old, ow, oh, _ = self._render(frame, *self._fade_from)
            if (ow, oh) == (w, h):
                t = (now - self._fade_t0) / self.fade_s
                buf, changed = nv12_blend(buf, old, t * t * (3 - 2 * t)), True
        self.output_size = (w, h)
        tw, th = (frame.height, frame.width) if rotate % 180 else (frame.width, frame.height)
        (cw, ch), rect = aspect_layout(*capped_size(tw, th, self._max_h), self._aspect)
        if (cw, ch) == (w, h) or rect[2:] != (w, h):
            self.canvas = None
            return buf, w, h, changed
        # _render already scaled the picture to rect's size (see _geometry)
        self.canvas = (cw, ch, rect)
        return nv12_letterbox(buf, w, h, (cw, ch), rect), cw, ch, True

    def _geometry(self, tw: int, th: int) -> tuple[tuple[int, int, int, int] | None, tuple[int, int]]:
        """(Zoom & Pan crop, size of the picture) for a transformed tw x th frame: the 720p cap, then
        shrunk to fit inside the letterbox when an aspect ratio is set."""
        out = capped_size(tw, th, self._max_h)
        if self._aspect:
            _canvas, (_x, _y, pw, ph) = aspect_layout(*out, self._aspect)
            out = (pw, ph)
        return self.zoom_crop(tw, th), out

    def _render(self, frame: av.VideoFrame, colour, look) -> tuple[np.ndarray, int, int, bool]:
        """(nv12 buffer, width, height, changed?) after mirror/flip/rotate, the colour table and the look's optical effects.

        On the GPU (gpu.py, step 4b) the whole chain is one upload and one readback, unless Zoom or
        the 720p cap needs swscale between the transform and the colour: then the transform and
        the resize stay on the CPU and the GPU does the colour and the effects."""
        mirror, flip, rotate = self.effective_transform()
        fx = look if look is not None and look.has_effects else None
        w0, h0 = frame.width, frame.height
        tw, th = (h0, w0) if rotate % 180 else (w0, h0)
        crop, out = self._geometry(tw, th)
        if crop is None and out == (tw, th) and (mirror or flip or rotate or colour is not None or fx is not None):
            done = self._gpu_chain(frame.to_ndarray(), w0, h0, mirror, flip, rotate, colour, fx)
            if done is not None:
                buf, w, h = done
                return buf, w, h, True
        buf, w, h = nv12_transform(frame.to_ndarray(), w0, h0, mirror, flip, rotate)
        changed = bool(mirror or flip or rotate)
        if crop is not None or out != (w, h):  # after mirror/rotate, so pan moves the way the picture looks
            buf, changed = nv12_zoom(buf, w, h, crop or (0, 0, w, h), out), True
            w, h = out
        if colour is not None or fx is not None:
            done = self._gpu_chain(buf, w, h, False, False, 0, colour, fx)
            if done is not None:
                return done[0], w, h, True
        self._gpu_used = False  # the CPU from here (the look's effects may still go to the GPU)
        owned = False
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

    def _gpu_chain(self, buf: np.ndarray, w: int, h: int, mirror: bool, flip: bool, rotate: int,
                   colour, fx) -> tuple[np.ndarray, int, int] | None:
        """Transform + colour + effects on the GPU; None (use the CPU) when it can't."""
        if w % 2 or h % 2:
            return None
        try:
            g = self._gpu()
            if g is None:
                self._gpu_used = False
                return None
            done = g.process(buf, w, h, mirror, flip, rotate, tables=colour, proc=fx)
            self._gpu_used = True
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
            # usage timer: EyeX1 is delivering video to the virtual camera / phone audio to VB-Cable
            "camera_active": bool(self._vcam_enabled and phone_video and self._vcam.device and fps > 0),
            "mic_active": bool(self._client is not None and self._audio_ok and status.get("audio") is not False),
        }
        if self._source is not None:
            stats["source"] = self._source.name
        if status:  # the phone's STATUS: what it sends (its card 02) and its battery
            phone_audio = status.get("audio") is not False
            stats["phone_video"] = phone_video
            stats["phone_audio"] = phone_audio
            if not phone_audio:
                stats["audio"] = "off on the phone"
        for key in ("battery", "charging", "temp_c"):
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
