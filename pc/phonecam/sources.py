"""Local video sources (no phone): a still image, a video or GIF (looped), or a PC webcam, fed
through the same output path as the phone stream (transform, LUT, virtual camera, preview).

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
VIRTUAL_CAMERAS = ("EyeX1", "OBS Virtual Camera")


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
    name = "Image"
    paced = True

    def __init__(self, path: str, fps: int = 30):
        self.path, self.fps = path, fps
        self._frame: av.VideoFrame | None = None

    def open(self) -> int:
        try:
            with av.open(self.path) as c:
                frame = next(c.decode(video=0))
        except (OSError, av.FFmpegError, StopIteration) as e:
            raise SourceError(f"cannot open image {os.path.basename(self.path)}: {e}") from None
        w, h = fit_size(frame.width, frame.height)
        self._frame = frame.reformat(width=w, height=h, format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG")
        log.info("image source %s: %dx%d", self.path, w, h)
        return self.fps

    def read(self) -> av.VideoFrame:
        if self._frame is None:
            raise SourceError("image not open")
        return self._frame

    def close(self) -> None:
        self._frame = None


def _decode_frames(path: str):
    """(container, frame iterator) of a file's first video stream, decoded on ffmpeg's threads."""
    c = av.open(path)
    if not c.streams.video:
        c.close()
        raise SourceError(f"{os.path.basename(path)} has no picture")
    stream = c.streams.video[0]
    stream.thread_type = "AUTO"
    return c, c.decode(stream)


def is_animated(path: str) -> bool:
    """True when the file has more than one picture (a video or an animated GIF/WebP)."""
    try:
        c, frames = _decode_frames(path)
    except (OSError, av.FFmpegError, SourceError):
        return False
    try:
        next(frames)
        next(frames)
        return True
    except (StopIteration, OSError, av.FFmpegError):
        return False
    finally:
        c.close()


def media_source(path: str, fps: int = 30):
    """The source for a picture file: VideoSource when it moves, else ImageSource."""
    return VideoSource(path, fps) if is_animated(path) else ImageSource(path, fps)


class VideoSource:
    """A video file or an animated GIF, looped, without its sound. Delivered at a steady `fps`
    (the virtual camera wants a constant rate): each read returns the file's frame for the time
    since it started, repeating or skipping frames, so uneven GIF delays play at the right speed."""
    name = "Video"
    paced = True
    MIN_FRAME_S = 0.02  # a GIF delay of 0 (or 1/100 s) plays at 50 fps, as browsers do

    def __init__(self, path: str, fps: int = 30, clock=None):
        import time

        self.path, self.fps = path, fps
        self._clock = clock or time.monotonic
        self._container = None
        self._frames = None
        self._size: tuple[int, int] | None = None
        self._cur: av.VideoFrame | None = None  # the frame on screen (NV12, fitted)
        self._cur_end = 0.0  # where the frame on screen ends, in s from the loop's first frame
        self._first_start = 0.0  # file time of the loop's first frame
        self._t0 = 0.0  # clock when playing started
        self._offset = 0.0  # seconds played in earlier loops

    def open(self) -> int:
        try:
            self._container, self._frames = _decode_frames(self.path)
            first = self._next_raw()
        except (OSError, av.FFmpegError) as e:
            self.close()
            raise SourceError(f"cannot open video {os.path.basename(self.path)}: {e}") from None
        if first is None:
            self.close()
            raise SourceError(f"{os.path.basename(self.path)} has no frames")
        frame, start, end = first
        self._size = fit_size(frame.width, frame.height)
        self._cur, self._cur_end = self._convert(frame), end - start
        self._t0, self._offset, self._first_start = self._clock(), 0.0, start
        log.info("video source %s: %dx%d", self.path, *self._size)
        return self.fps

    def _next_raw(self):
        """(frame, start s, end s) of the next decoded frame, or None at the end of the file."""
        try:
            frame = next(self._frames)
        except StopIteration:
            return None
        start = float(frame.time) if frame.time is not None else 0.0
        dur = None
        if frame.duration and frame.time_base:
            dur = float(frame.duration * frame.time_base)
        if not dur:
            rate = self._container.streams.video[0].average_rate
            dur = 1 / float(rate) if rate else 1 / self.fps
        return frame, start, start + max(self.MIN_FRAME_S, dur)

    def _convert(self, frame: av.VideoFrame) -> av.VideoFrame:
        w, h = self._size
        return frame.reformat(width=w, height=h, format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG")

    def _rewind(self) -> None:
        try:
            self._container.seek(0)
            self._frames = self._container.decode(self._container.streams.video[0])
        except (OSError, av.FFmpegError):
            self._container.close()
            self._container, self._frames = _decode_frames(self.path)

    def read(self) -> av.VideoFrame:
        if self._cur is None:
            raise SourceError("video not open")
        t = self._clock() - self._t0 - self._offset  # file time (since the first frame) to show now
        if t > self._cur_end + 1.0:  # far behind (a stall): carry on from here instead of racing
            self._t0 += t - self._cur_end
            t = self._cur_end
        try:
            while t >= self._cur_end:
                nxt = self._next_raw()
                if nxt is None:  # end: loop (a one-frame file just keeps its frame)
                    self._offset += self._cur_end
                    t -= self._cur_end
                    self._rewind()
                    nxt = self._next_raw()
                    if nxt is None:
                        raise SourceError(f"{os.path.basename(self.path)}: no frames after rewinding")
                    first = True
                else:
                    first = False
                frame, start, end = nxt
                if first:
                    self._first_start = start
                end -= self._first_start
                if t < end:  # convert only the frame that is shown
                    self._cur = self._convert(frame)
                self._cur_end = end
        except (OSError, av.FFmpegError) as e:
            raise SourceError(f"video {os.path.basename(self.path)} stopped: {e}") from None
        return self._cur

    def close(self) -> None:
        c, self._container, self._frames, self._cur = self._container, None, None, None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass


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
