"""Photo and video capture of the output: what the virtual camera gets, after every effect.

- `save_photo` writes one NV12 output frame as a PNG.
- `Recorder` writes the output frames (and the phone's mic, when it is the source) to an MP4: H.264 on the
  GPU's encoder when there is one (NVENC, AMF, Quick Sync), else x264, and AAC audio. Frames come from the
  pipeline's worker thread and audio from the network thread; both only queue, and one encoder thread does
  the work, so recording never slows the live camera. When the encoder can't keep up, frames are dropped
  from the recording (counted), never from the camera.

No Qt here; the UI picks the folders (`default_photos_dir` / `default_videos_dir`).
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

log = logging.getLogger(__name__)

AUDIO_RATE = 48000  # the phone's mic: 48 kHz mono s16 (audio.RATE)
VIDEO_QUEUE = 8  # output frames waiting for the encoder before new ones are dropped from the recording
# Hardware encoders first (cheapest for the live camera), then x264. Each is tried by opening it.
ENCODERS = ("h264_nvenc", "h264_amf", "h264_qsv", "libx264")
ENCODER_OPTIONS = {
    "h264_nvenc": {"preset": "p4", "rc": "vbr", "cq": "21"},
    "h264_amf": {"quality": "balanced", "rc": "cqp", "qp_i": "20", "qp_p": "22"},
    "h264_qsv": {"preset": "medium", "global_quality": "22"},
    "libx264": {"preset": "veryfast", "crf": "20"},
}


def _known_folder(name: str) -> Path:
    """Windows' Pictures / Videos folder (follows a moved folder), else ~/Pictures / ~/Videos."""
    home = Path.home()
    if os.name == "nt":
        try:
            import winreg

            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            value = {"Pictures": "My Pictures", "Videos": "My Video"}[name]
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, value)[0]))
        except OSError:
            pass
    return home / name


def default_photos_dir() -> Path:
    return _known_folder("Pictures") / "Pixe11"


def default_videos_dir() -> Path:
    return _known_folder("Videos") / "Pixe11"


def capture_path(folder: Path, kind: str, ext: str, now: float | None = None) -> Path:
    """A new file name in `folder`: Pixe11 photo 2026-12-11 14-03-22.png (a number added if it exists)."""
    stamp = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(now))
    path = folder / f"Pixe11 {kind} {stamp}.{ext}"
    n = 2
    while path.exists():
        path = folder / f"Pixe11 {kind} {stamp} ({n}).{ext}"
        n += 1
    return path


def nv12_frame(buf: np.ndarray, w: int, h: int) -> av.VideoFrame:
    """An NV12 output buffer (h*3/2 x w) as a PyAV frame (BT.709, limited range, like the camera)."""
    frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(buf[: h * 3 // 2, :w]), format="nv12")
    frame.colorspace, frame.color_range = av.video.reformatter.Colorspace.ITU709, 1  # 1 = MPEG (limited)
    return frame


def save_photo(buf: np.ndarray, w: int, h: int, folder: Path) -> Path:
    """Write the NV12 frame as a PNG in `folder` (made if missing); returns the path."""
    folder.mkdir(parents=True, exist_ok=True)
    rgb = nv12_frame(buf, w, h).reformat(format="rgb24", src_colorspace="ITU709", src_color_range="MPEG",
                                         dst_color_range="JPEG")
    path = capture_path(folder, "photo", "png")
    enc = av.CodecContext.create("png", "w")
    enc.width, enc.height, enc.pix_fmt = w, h, "rgb24"
    data = b"".join(bytes(p) for p in enc.encode(rgb)) + b"".join(bytes(p) for p in enc.encode(None))
    path.write_bytes(data)
    return path


@dataclass
class RecordingResult:
    path: Path
    seconds: float
    frames: int
    dropped: int  # frames the encoder couldn't keep up with (left out of the file, not the camera)
    encoder: str
    error: str = ""


class Recorder:
    """One recording at a time. `start` opens the file; `add_frame` / `add_audio` queue from any thread;
    `stop` finishes the file and returns a RecordingResult."""

    def __init__(self, encoders: tuple[str, ...] = ENCODERS):
        self._encoders = encoders
        self._lock = threading.Lock()
        self._q: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        self._audio: list[bytes] = []  # PCM waiting for the encoder thread (guarded by _lock)
        self._result: RecordingResult | None = None
        self._dropped = 0
        self.path: Path | None = None
        self.started_at = 0.0
        self.encoder = ""

    @property
    def recording(self) -> bool:
        return self._q is not None

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at if self.recording else 0.0

    def start(self, folder: Path, w: int, h: int, fps: int, audio: bool) -> Path:
        """Open a new MP4 for w x h frames (every later frame is scaled to this size) at about `fps`;
        with `audio`, an AAC track for add_audio. Raises OSError / av.FFmpegError when it can't."""
        if self.recording:
            raise RuntimeError("already recording")
        w, h = w // 2 * 2, h // 2 * 2
        folder.mkdir(parents=True, exist_ok=True)
        path = capture_path(folder, "video", "mp4")
        container = av.open(str(path), "w")
        try:
            vstream, name = self._open_video(container, w, h, fps)
            astream = None
            if audio:
                astream = container.add_stream("aac", rate=AUDIO_RATE)
                astream.layout = "mono"
                astream.bit_rate = 128_000
        except Exception:
            container.close()
            path.unlink(missing_ok=True)
            raise
        self.path, self.encoder, self._result, self._dropped = path, name, None, 0
        self._q = queue.Queue(VIDEO_QUEUE)
        with self._lock:
            self._audio = []
        self.started_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, args=(container, vstream, astream, w, h, self._q),
                                        name="phonecam-recorder", daemon=True)
        self._thread.start()
        log.info("recording %dx%d @ %d fps with %s%s to %s", w, h, fps, name, " + AAC" if audio else "", path)
        return path

    def _open_video(self, container, w: int, h: int, fps: int):
        """Add the first encoder that opens on this machine (tried on a scratch context first: a stream
        added to the container can't be taken out again)."""
        last = None
        for name in self._encoders:
            try:
                _configure(av.CodecContext.create(name, "w"), name, w, h, fps).open()
            except Exception as e:  # not on this machine (no such GPU, driver too old, ...)
                last = e
                log.info("encoder %s unavailable (%s)", name, e)
                continue
            stream = container.add_stream(name, rate=max(1, int(fps)))
            stream.time_base = Fraction(1, 1000)
            _configure(stream.codec_context, name, w, h, fps)
            return stream, name
        raise RuntimeError(f"no H.264 encoder could be opened ({last})")

    def add_frame(self, buf: np.ndarray, w: int, h: int) -> None:
        """Queue one NV12 output frame (copied). Dropped from the recording when the encoder is behind."""
        q = self._q
        if q is None:
            return
        item = (time.monotonic(), np.array(buf, copy=True), w, h)
        try:
            q.put_nowait(item)
        except queue.Full:
            self._dropped += 1

    def add_audio(self, pcm: bytes) -> None:
        """Queue 48 kHz mono s16 PCM (the phone's mic)."""
        if self._q is not None:
            with self._lock:
                self._audio.append(pcm)

    def stop(self) -> RecordingResult | None:
        """Finish the file (waits for the encoder thread); None when not recording."""
        q, thread = self._q, self._thread
        if q is None or thread is None:
            return None
        while thread.is_alive():  # the end marker; the queue may be full while the encoder drains it
            try:
                q.put(None, timeout=0.2)
                break
            except queue.Full:
                pass
        thread.join(timeout=30)
        self._q = self._thread = None
        result = self._result or RecordingResult(self.path, 0.0, 0, self._dropped, self.encoder,
                                                 "the encoder did not finish")
        self._dropped = 0
        log.info("recording finished: %s, %.1f s, %d frames, %d dropped%s", result.path, result.seconds,
                 result.frames, result.dropped, f", error: {result.error}" if result.error else "")
        return result

    # -- encoder thread ------------------------------------------------------

    def _run(self, container, vstream, astream, w: int, h: int, q: queue.Queue) -> None:
        frames, last_pts, t0, error = 0, -1, None, ""
        samples = 0  # audio samples written
        pix = vstream.codec_context.pix_fmt
        try:
            while True:
                item = q.get()
                if item is None:
                    break
                t, buf, fw, fh = item
                if t0 is None:
                    t0 = t
                pts = int(round((t - t0) * 1000))
                if pts <= last_pts:
                    pts = last_pts + 1  # strictly increasing
                last_pts = pts
                frame = nv12_frame(buf, fw, fh)
                if (fw, fh) != (w, h) or pix != "nv12":
                    frame = frame.reformat(width=w, height=h, format=pix, interpolation="BILINEAR")
                frame.pts, frame.time_base = pts, Fraction(1, 1000)
                for packet in vstream.encode(frame):
                    container.mux(packet)
                frames += 1
                if astream is not None:
                    samples = self._write_audio(container, astream, samples)
            for packet in vstream.encode(None):
                container.mux(packet)
            if astream is not None:
                samples = self._write_audio(container, astream, samples)
                for packet in astream.encode(None):
                    container.mux(packet)
        except Exception as e:
            log.exception("recording failed")
            error = str(e) or type(e).__name__
        finally:
            try:
                container.close()
            except Exception as e:
                error = error or f"could not finish the file ({e})"
        if frames == 0 and not error:
            error = "no video arrived while recording"
            Path(self.path).unlink(missing_ok=True)
        seconds = max(last_pts, 0) / 1000
        self._result = RecordingResult(self.path, seconds, frames, self._dropped, self.encoder, error)

    def _write_audio(self, container, astream, samples: int) -> int:
        with self._lock:
            chunks, self._audio = self._audio, []
        if not chunks:
            return samples
        pcm = np.frombuffer(b"".join(chunks), np.int16)
        if not len(pcm):
            return samples
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate, frame.pts, frame.time_base = AUDIO_RATE, samples, Fraction(1, AUDIO_RATE)
        for packet in astream.encode(frame):
            container.mux(packet)
        return samples + len(pcm)


def _configure(ctx, name: str, w: int, h: int, fps: int):
    """Size, pixel format, ms time base (frames are stamped when they arrive) and quality options."""
    ctx.width, ctx.height = w, h
    ctx.pix_fmt = "yuv420p" if name == "libx264" else "nv12"
    ctx.time_base = Fraction(1, 1000)
    ctx.framerate = Fraction(max(1, int(fps)), 1)
    ctx.bit_rate = 12_000_000
    ctx.options = dict(ENCODER_OPTIONS.get(name, {}))
    if name == "libx264" and w * h * fps > 1920 * 1080 * 30:  # the CPU can't do veryfast at 1080p60 and up
        ctx.options["preset"] = "ultrafast"
    return ctx
