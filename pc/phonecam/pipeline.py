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
        self._zoom = (0.0, 0.0, 0.0)  # Effects card Zoom, Pan X, Pan Y (-100..100 / 0..100)
        self.output_size: tuple[int, int] | None = None  # (w, h) of the last output frame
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

    def start_source(self, source) -> None:
        """Stream a local source (sources.ImageSource / WebcamSource) instead of the phone.
        States: "streaming" once the first frame is out, "source_failed" if it cannot open or
        stops delivering (with a message), "stopped" on disconnect()."""
        self.disconnect()
        self._status = {}
        self._phone_rotation = 0
        self._source = source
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
        """Effects card Zoom (0..100 = 1x..3x) and Pan X / Pan Y (-100..100)."""
        self._zoom = (float(zoom), float(pan_x), float(pan_y))

    def zoom_crop(self, w: int, h: int) -> tuple[int, int, int, int] | None:
        """The region of a w x h output frame that Zoom & Pan show, or None at 1x."""
        from .effects import Adjustments, zoom_crop

        z, px, py = self._zoom
        return zoom_crop(Adjustments(fx_zoom=z, fx_pan_x=px, fx_pan_y=py), w, h) if z else None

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
        """(nv12 buffer, width, height, changed?) after mirror/flip/rotate, the colour table and the look's optical effects.

        On the GPU (gpu.py, step 4b) the whole chain is one upload and one readback, unless Zoom or
        the 720p cap needs swscale between the transform and the colour: then the transform and
        the resize stay on the CPU and the GPU does the colour and the effects."""
        mirror, flip, rotate = self.effective_transform()
        colour, look = self._colour, self._look
        fx = look if look is not None and look.has_effects else None
        w0, h0 = frame.width, frame.height
        tw, th = (h0, w0) if rotate % 180 else (w0, h0)
        crop = self.zoom_crop(tw, th)
        out = capped_size(tw, th, self._max_h)
        if crop is None and out == (tw, th) and (mirror or flip or rotate or colour is not None or fx is not None):
            done = self._gpu_chain(frame.to_ndarray(), w0, h0, mirror, flip, rotate, colour, fx)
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
