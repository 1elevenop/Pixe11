"""Local video sources (no phone): a picture or video file, or a PC webcam, fed through the same output
path as the phone stream (transform, LUT, virtual camera, preview).

A source is opened and read on the pipeline's source thread:
    fps = source.open()       # may raise SourceError
    frame = source.read()     # av.VideoFrame (any pixel format); may raise SourceError
    source.close()
`paced`: True when read() returns immediately (the pipeline then paces to `fps`), False when
read() itself blocks until the next frame (a webcam).
"""
from __future__ import annotations

import logging
import os

import av

log = logging.getLogger("phonecam.sources")

IMAGE_MAX = (1920, 1080)  # a still image is scaled to fit inside this box
WEBCAM_MODES = [(1920, 1080, 30), (1280, 720, 30), None]  # tried in order; None = the device default
# Our own output and the OBS one must never be offered as an input (it would feed itself).
VIRTUAL_CAMERAS = ("Pixe11", "EyeX1", "OBS Virtual Camera")  # EyeX1: the camera before the rename


def parse_dshow_devices(messages: list[str]) -> list[str]:
    """Video device names from ffmpeg's `-list_devices` log lines (a quoted name, then "(video" or
    "(audio" as the next token)."""
    names, last = [], None
    for msg in (m.strip() for m in messages):
        if len(msg) >= 2 and msg[0] == msg[-1] == '"':
            last = msg[1:-1]
        elif msg.startswith("(video") and last:
            names.append(last)
            last = None
        elif msg.startswith("(audio"):
            last = None
    return names


def list_webcams() -> list[str]:
    """PC cameras by DirectShow name, without our own and OBS's virtual camera."""
    import av.logging

    old = av.logging.get_level()
    av.logging.set_level(av.logging.INFO)
    try:
        with av.logging.Capture() as logs:
            try:
                av.open("dummy", format="dshow", options={"list_devices": "true"})
            except Exception:
                pass  # listing always "fails" after printing the devices
    finally:
        av.logging.set_level(old)
    names = parse_dshow_devices([msg for _lvl, _name, msg in logs])
    return [n for n in dict.fromkeys(names) if n not in VIRTUAL_CAMERAS]


class SourceError(Exception):
    """A source could not be opened or stopped delivering frames; the message says why."""


def fit_size(w: int, h: int, box: tuple[int, int] = IMAGE_MAX) -> tuple[int, int]:
    """Scale (w, h) down to fit inside `box` keeping the aspect, as multiples of 4 (>= 4)."""
    scale = min(1.0, box[0] / w, box[1] / h)
    return max(4, int(w * scale) // 4 * 4), max(4, int(h * scale) // 4 * 4)


class ImageSource:
    """A picture or video file as the camera: a still image is sent as it is; a file with more than one
    frame (a GIF or a video) plays on a loop at its own speed, without sound. Frames are picked by their
    timestamps against a clock that advances one output frame per read, so a GIF's per-frame delays and
    a video's frame rate are kept whatever the output rate."""

    name = "Image"
    paced = True

    def __init__(self, path: str, fps: int = 30):
        self.path, self.fps = path, fps
        self.animated = False
        self._frame: av.VideoFrame | None = None  # the frame being shown (NV12, fitted)
        self._size = (0, 0)
        self._container = None
        self._frames = None  # the decode iterator of an animated file
        self._next: av.VideoFrame | None = None  # decoded, its time not reached yet
        self._origin = 0.0  # time of the file's first frame
        self._period = 1 / 30  # spacing for frames without a timestamp, and the last frame's duration
        self._last_t = 0.0  # time of the last decoded frame, from the start of the loop
        self._last_dur = 1 / 30  # how long that frame shows
        self._clock = 0.0  # time now, from the start of the loop
        self._started = False

    def _decode(self):
        c = av.open(self.path)
        if not c.streams.video:
            c.close()
            raise SourceError(f"{os.path.basename(self.path)} has no picture")
        stream = c.streams.video[0]
        stream.thread_type = "AUTO"
        return c, c.decode(stream), stream

    def _fit(self, frame: av.VideoFrame) -> av.VideoFrame:
        w, h = self._size
        return frame.reformat(width=w, height=h, format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG")

    def _time(self, frame: av.VideoFrame) -> float:
        t = frame.time
        return self._last_t + self._last_dur if t is None else t - self._origin

    def _duration(self, frame: av.VideoFrame) -> float:
        """How long `frame` shows (a GIF's own delay); the frame spacing when the file doesn't say."""
        d, tb = getattr(frame, "duration", None), frame.time_base
        return float(d * tb) if d and tb else self._period

    def open(self) -> int:
        try:
            c, frames, stream = self._decode()
            first = next(frames)
            second = next(frames, None)
        except (OSError, av.FFmpegError, StopIteration) as e:
            raise SourceError(f"cannot open {os.path.basename(self.path)}: {e or 'no picture'}") from None
        self._size = fit_size(first.width, first.height)
        self._frame = self._fit(first)
        if second is None:
            c.close()
            log.info("image source %s: %dx%d", self.path, *self._size)
            return self.fps
        self.animated = True
        rate = stream.average_rate or stream.guessed_rate
        if rate and stream.codec_context.name != "gif":  # a GIF's rate is meaningless: keep 30 and its delays
            self.fps = max(1, min(60, round(float(rate))))
            self._period = 1 / float(rate)
        self._container, self._frames = c, frames
        self._origin = first.time or 0.0
        self._last_t, self._last_dur = 0.0, self._duration(first)
        self._next = second
        log.info("animated source %s: %dx%d, %d fps out", self.path, *self._size, self.fps)
        return self.fps

    def read(self) -> av.VideoFrame:
        if self._frame is None:
            raise SourceError("image not open")
        if not self.animated:
            return self._frame
        if not self._started:  # the first read shows the first frame
            self._started = True
            return self._frame
        self._clock += 1 / self.fps
        shown = None
        try:
            while self._next is not None and self._time(self._next) <= self._clock + 1e-6:
                shown, self._last_t = self._next, self._time(self._next)
                self._last_dur = self._duration(shown)
                self._next = next(self._frames, None)
            if self._next is None and self._clock >= self._last_t + self._last_dur - 1e-6:
                shown = self._restart()
        except (OSError, av.FFmpegError) as e:
            raise SourceError(f"{os.path.basename(self.path)} stopped: {e}") from None
        if shown is not None:
            self._frame = self._fit(shown)
        return self._frame

    def _restart(self) -> av.VideoFrame:
        """Back to the start of the file (reopened: seeking a GIF or some videos to 0 isn't reliable)."""
        self._close_container()
        c, frames, _ = self._decode()
        self._container, self._frames = c, frames
        first = next(frames, None)
        if first is None:
            raise SourceError(f"{os.path.basename(self.path)}: no frames on replay")
        self._clock, self._last_t, self._last_dur = 0.0, 0.0, self._duration(first)
        self._next = next(frames, None)
        return first

    def _close_container(self) -> None:
        c, self._container, self._frames = self._container, None, None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def close(self) -> None:
        self._close_container()
        self._frame, self._next = None, None


class WebcamSource:
    paced = False

    def __init__(self, device: str):
        self.device = device
        self.name = f"Webcam: {device}"
        self._container = None
        self._frames = None

    def open(self) -> int:
        if self.device in VIRTUAL_CAMERAS:
            raise SourceError(f"{self.device} is a virtual camera, not a webcam")
        last = None
        for mode in WEBCAM_MODES:
            opts = {"rtbufsize": "128M"}
            if mode:
                opts.update(video_size=f"{mode[0]}x{mode[1]}", framerate=str(mode[2]))
            try:
                self._container = av.open(f"video={self.device}", format="dshow", options=opts)
            except (OSError, av.FFmpegError) as e:
                last = e
                continue
            stream = self._container.streams.video[0]
            self._frames = self._container.decode(stream)
            rate = stream.average_rate or stream.guessed_rate or 30
            log.info("webcam %s: %dx%d @ %s", self.device, stream.codec_context.width,
                     stream.codec_context.height, rate)
            return max(1, round(float(rate)))
        raise SourceError(f"cannot open webcam {self.device}: {last}")

    def read(self) -> av.VideoFrame:
        try:
            return next(self._frames)
        except (StopIteration, OSError, av.FFmpegError) as e:
            raise SourceError(f"webcam {self.device} stopped: {e or 'no more frames'}") from None

    def close(self) -> None:
        c, self._container, self._frames = self._container, None, None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
