"""Photo and video capture of the output: what the virtual camera gets, after every effect.

- `save_photo` writes one NV12 output frame as a PNG.
- `Recorder` writes the output frames (and the phone's mic, when it is the source) to an MP4: H.264 on the
  GPU's encoder when there is one (NVENC, AMF, Quick Sync), else x264, and AAC audio. Frames come from the
  pipeline's worker thread and audio from the network thread; both only queue, and one encoder thread does
  the work, so recording never slows the live camera. When the encoder can't keep up, frames are dropped
  from the recording (counted), never from the camera. The file is written in parts of about 1 s, so it
  opens even when the app ends in the middle of a recording; `stop` makes it an ordinary MP4. After an
  error `check_after_error` finds out what the file still has.
- `SoundTrack` puts the sound at its place in the video: silence where the mic was off.

No Qt here; the UI picks the folders (`default_photos_dir` / `default_videos_dir`).
"""
from __future__ import annotations

import io
import logging
import os
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

log = logging.getLogger(__name__)

AUDIO_RATE = 48000  # the phone's mic: 48 kHz mono s16 (audio.RATE)
VIDEO_QUEUE = 8  # output frames waiting for the encoder before new ones are dropped from the recording
SOUND_WAITING = 6000  # chunks of sound (the phone sends 10 ms each) that wait at most; then the oldest go
PAUSE_S = 0.5  # no new frame for this long: the sound is written without one
FAILED_WAIT_S = 5.0  # stop() after an error: how long the file may take to close and to be checked
EMPTY_BYTES = 4096  # check_after_error never deletes a file of this size or more
# FFmpeg writes a file that is complete after every part of 1 s, and makes it an ordinary MP4 at the end.
# flush_packets: each part goes to the disk at once (a still picture would stay in FFmpeg's buffer for long).
FILE_OPTIONS = {"movflags": "+hybrid_fragmented", "frag_duration": "1000000", "flush_packets": "1"}

# SoundTrack, in seconds
HOLD_S = 1.0  # sound waits this long, to tell a delay on the network from a mic that was off
SLACK_S = 0.05  # smaller differences are left alone
FILL_AFTER_S, FILL_TO_S = 3.5, 3.0  # no sound for longer than the first: silence up to the second behind the
# video. More than net.IDLE_TIMEOUT (3 s), so sound that is only late still finds its place.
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
    at_stop: bool = False  # the error came while stop() finished the file, not before
    playable: bool = True  # after an error: a picture could be read from the file
    kept: bool = True  # False: the error left nothing in the file, and it was deleted


def check_after_error(path: Path) -> tuple[bool, bool]:
    """What an error left of the recording `path`: (playable, kept) of RecordingResult. A file with nothing in
    it is deleted, but only a small one whose own bytes say so. Even 1 s of a still picture is a small file,
    so when the check itself fails (a virus scanner holds the file, the drive is gone) the file stays."""
    try:
        size = path.stat().st_size
        if size >= EMPTY_BYTES:
            return _has_picture(str(path)), True
        with open(path, "rb", buffering=0) as f:
            data = f.read(size)
        if len(data) < size:
            raise OSError("the file could not be read to its end")
        if _has_picture(io.BytesIO(data)):  # from memory: here only the content can make it fail
            return True, True
    except FileNotFoundError:
        return False, not path.parent.exists()  # with its folder gone too, the file may be on the lost drive
    except Exception as e:
        log.warning("%s could not be checked (%s)", path, e)
        return False, True
    try:
        path.unlink()
    except OSError as e:
        log.info("%s is empty and could not be deleted (%s)", path, e)
    return False, False


def _has_picture(file) -> bool:
    """Whether the first picture of a video (a path or a file object) can be decoded. Reads only the start of
    the file (ignidx: FFmpeg does not look for all its parts). Raises when the file can't be read."""
    try:
        with av.open(file, options={"fflags": "+ignidx"}) as c:
            return next(c.decode(video=0), None) is not None
    except (av.InvalidDataError, av.EOFError):
        return False


def _reason(e: Exception) -> str:
    """Why it failed, in short: "No space left on device", without the number and the path."""
    return getattr(e, "strerror", None) or str(e) or type(e).__name__


class SoundTrack:
    """The sound of a recording on the video's clock. `add` each chunk (48 kHz mono s16) with the time it
    came; `take` gives what can be written now, one piece after the other from the video's first frame (`t0`)
    on, silence included.

    The time a chunk came is not enough to place it: after a Wi-Fi stall the late sound comes all at once.
    So a chunk waits HOLD_S, and only a delay that all chunks of that time share is a real gap, which
    becomes silence. Sound from before the video, or for a time that is already filled, is cut. With no
    sound at all the track still follows the video: the file's parts need both."""

    _SILENCE = np.zeros(AUDIO_RATE, np.int16)

    def __init__(self, t0: float):
        self._t0 = t0
        self._waiting: deque[tuple[float, np.ndarray]] = deque(maxlen=SOUND_WAITING)
        self._written = 0  # samples given out by take()

    def add(self, t: float, pcm: bytes) -> None:
        samples = np.frombuffer(pcm, np.int16, count=len(pcm) // 2)
        if len(samples):
            self._waiting.append((t, samples))

    def take(self, now: float, final: bool = False) -> list[np.ndarray]:
        """The pieces to write at `now` (the video's time); `final`: everything that still waits."""
        pieces: list[np.ndarray] = []
        slack = SLACK_S * AUDIO_RATE
        while self._waiting and (final or now - self._waiting[0][0] >= HOLD_S):
            late = self._lateness()
            _, samples = self._waiting.popleft()
            if late > slack:
                self._add_silence(pieces, late)
            elif late < -slack:
                samples = samples[-late:]
            if len(samples):
                pieces.append(samples)
                self._written += len(samples)
        behind = (now - self._t0) * AUDIO_RATE - self._written
        if not self._waiting and behind > FILL_AFTER_S * AUDIO_RATE:
            self._add_silence(pieces, round(behind - FILL_TO_S * AUDIO_RATE))
        return pieces

    def _lateness(self) -> int:
        """Samples that the first waiting chunk is behind its place: the least of all chunks that came
        within HOLD_S of it (less than 0: it is early)."""
        first, end, late = self._waiting[0][0], self._written, float("inf")
        for t, samples in self._waiting:
            if t - first > HOLD_S:
                break
            end += len(samples)
            late = min(late, (t - self._t0) * AUDIO_RATE - end)
        return round(late)

    def _add_silence(self, pieces: list[np.ndarray], n: int) -> None:
        self._written += n
        while n > 0:  # at most 1 s each, all from the same zeros
            pieces.append(self._SILENCE[:n])
            n -= len(pieces[-1])


class Recorder:
    """One recording at a time. `start` opens the file; `add_frame` / `add_audio` queue from any thread;
    `stop` finishes the file and returns a RecordingResult. When the file can't be written any more (disk
    full, drive gone), `failed` says why at once; `stop` is still needed."""

    def __init__(self, encoders: tuple[str, ...] = ENCODERS):
        self._encoders = encoders
        self._lock = threading.Lock()
        self._q: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        # (time it came, PCM) waiting for the encoder thread, also before the first frame (guarded by _lock).
        # Each recording has its own, like _q: a thread that stop() gave up on can't take a later one's sound.
        self._audio: deque[tuple[float, bytes]] = deque(maxlen=SOUND_WAITING)
        self._result: RecordingResult | None = None
        self._dropped = 0
        self.path: Path | None = None
        self.started_at = 0.0
        self.encoder = ""
        self.failed = ""  # why the recording can't go on; "" while all is well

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
        container = av.open(str(path), "w", options=dict(FILE_OPTIONS))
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
        self.path, self.encoder, self._result, self._dropped, self.failed = path, name, None, 0, ""
        with self._lock:
            self._audio = deque(maxlen=SOUND_WAITING)
        self._q = queue.Queue(VIDEO_QUEUE)
        self.started_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="phonecam-recorder", daemon=True,
                                        args=(path, container, vstream, astream, w, h, self._q, self._audio))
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
        if q is None or self.failed:
            return
        item = (time.monotonic(), np.array(buf, copy=True), w, h)
        try:
            q.put_nowait(item)
        except queue.Full:
            self._dropped += 1

    def add_audio(self, pcm: bytes) -> None:
        """Queue 48 kHz mono s16 PCM (the phone's mic), as it comes: its time is its place in the video."""
        if self._q is not None and not self.failed:
            with self._lock:
                self._audio.append((time.monotonic(), pcm))

    def stop(self) -> RecordingResult | None:
        """Finish the file (waits for the encoder thread); None when not recording."""
        q, thread = self._q, self._thread
        if q is None or thread is None:
            return None
        at_stop = not self.failed  # else the recording had ended before
        while thread.is_alive():  # the end marker; the queue may be full while the encoder drains it
            try:
                q.put(None, timeout=0.2)
                break
            except queue.Full:
                if self.failed:  # nothing is taken from the queue any more
                    break
        thread.join(timeout=FAILED_WAIT_S if self.failed else 30)
        with self._lock:
            self._q = self._thread = None
            result = self._result
        if result is None:  # the thread hangs, so nobody knows what is in the file
            result = RecordingResult(self.path, 0.0, 0, self._dropped, self.encoder,
                                     self.failed or "the encoder did not finish", playable=False)
        result.at_stop = at_stop and bool(result.error)
        self._dropped = 0
        log.info("recording finished: %s, %.1f s, %d frames, %d dropped%s", result.path, result.seconds,
                 result.frames, result.dropped, f", error: {result.error}" if result.error else "")
        return result

    # -- encoder thread ------------------------------------------------------

    def _run(self, path: Path, container, vstream, astream, w: int, h: int, q: queue.Queue,
             audio: deque[tuple[float, bytes]]) -> None:
        frames, last_pts, t0, error = 0, -1, None, ""
        t, sound, samples = 0.0, None, 0  # the last frame's time, SoundTrack, audio samples written
        pix = vstream.codec_context.pix_fmt
        try:
            while True:
                try:
                    item = q.get(timeout=PAUSE_S)
                except queue.Empty:
                    if sound is not None and audio:  # the video pauses, the sound goes on
                        samples = self._write_audio(container, astream, audio, sound, samples, time.monotonic())
                    continue
                if item is None:
                    break
                t, buf, fw, fh = item
                if t0 is None:
                    t0 = t
                    sound = SoundTrack(t0) if astream is not None else None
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
                if sound is not None:
                    samples = self._write_audio(container, astream, audio, sound, samples, t)
            for packet in vstream.encode(None):
                container.mux(packet)
            if sound is not None:
                self._write_audio(container, astream, audio, sound, samples, t, final=True)
                for packet in astream.encode(None):
                    container.mux(packet)
        except Exception as e:
            log.exception("recording failed")
            # Before the file is closed, which can take long on a drive that has a problem
            error = _reason(e)
            if self._thread is threading.current_thread():
                self.failed = error
        finally:
            try:
                container.close()
            except Exception as e:
                log.warning("could not finish %s (%s)", path, e)
                error = error or _reason(e)
        if self._thread is not threading.current_thread():
            return  # stop() gave up on this file: the fields may belong to a newer recording
        error = self.failed or error
        if frames == 0 and not error:
            error = "no video arrived while recording"
        playable, kept = check_after_error(path) if error else (True, True)
        result = RecordingResult(path, max(last_pts, 0) / 1000, frames, self._dropped, self.encoder, error,
                                 playable=playable, kept=kept)
        with self._lock:
            if self._thread is threading.current_thread():  # stop() did not give up during the check
                self._result = result

    def _write_audio(self, container, astream, audio: deque[tuple[float, bytes]], sound: SoundTrack, samples: int,
                     now: float, final: bool = False) -> int:
        """Write the sound that is due at `now`, after the `samples` written so far; returns the new count."""
        with self._lock:
            chunks = list(audio)
            audio.clear()
        for t, pcm in chunks:
            sound.add(t, pcm)
        for piece in sound.take(now, final):
            frame = av.AudioFrame.from_ndarray(piece.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate, frame.pts, frame.time_base = AUDIO_RATE, samples, Fraction(1, AUDIO_RATE)
            for packet in astream.encode(frame):
                container.mux(packet)
            samples += len(piece)
        return samples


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
