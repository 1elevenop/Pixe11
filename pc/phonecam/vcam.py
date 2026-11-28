"""Output of NV12 frames to the EyeX1 virtual camera (pc/native/eyex1-cam, a softcam build).

The camera driver is a DirectShow filter registered once by pc/tools/install_vcam.ps1. Frames
reach it through shared memory written by the DLL's sender API (scCreateCamera / scSendFrame),
which takes top-down BGR24 at a size that is a multiple of 4.
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from pathlib import Path

import av
import numpy as np

log = logging.getLogger("phonecam.vcam")

CAMERA_NAME = "EyeX1"
INSTALLED_DLL = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "EyeX1" / "eyex1cam.dll"
NOT_INSTALLED = "EyeX1 camera is not installed (run pc\\tools\\install_vcam.ps1)"


class VirtualCamUnavailable(Exception):
    """The virtual camera could not be opened or written to."""


_dll: ctypes.CDLL | None = None
_dll_lock = threading.Lock()


def _load_dll() -> ctypes.CDLL:
    global _dll
    with _dll_lock:
        if _dll is None:
            if not INSTALLED_DLL.exists():
                raise VirtualCamUnavailable(NOT_INSTALLED)
            dll = ctypes.CDLL(str(INSTALLED_DLL))
            dll.scCreateCamera.restype = ctypes.c_void_p
            dll.scCreateCamera.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_float]
            dll.scSendFrame.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            dll.scDeleteCamera.argtypes = [ctypes.c_void_p]
            _dll = dll
        return _dll


class EyeX1Camera:
    """One open EyeX1 camera of a fixed size. `send` takes an NV12 buffer of that size."""

    def __init__(self, width: int, height: int, fps: int):
        if width % 4 or height % 4:
            raise VirtualCamUnavailable(f"size {width}x{height} is not a multiple of 4")
        dll = _load_dll()
        # framerate 0: scSendFrame does not sleep; the pipeline already runs at the source's rate.
        handle = dll.scCreateCamera(width, height, 0.0)
        if not handle:
            raise VirtualCamUnavailable("EyeX1 camera is in use by another program")
        self._dll, self._handle = dll, handle
        self.width, self.height = width, height
        self.device = CAMERA_NAME

    def send(self, frame_nv12: np.ndarray) -> None:
        bgr = av.VideoFrame.from_ndarray(frame_nv12, format="nv12").reformat(format="bgr24").to_ndarray()
        bgr = np.ascontiguousarray(bgr)
        self._dll.scSendFrame(self._handle, bgr.ctypes.data)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            self._dll.scDeleteCamera(handle)


class VirtualCamOutput:
    """Opens the camera for the current frame size (reopening on a size change) and retries a
    failed open at most every `retry_interval_s`. `send` and `close` may be called from
    different threads."""

    def __init__(self, opener=EyeX1Camera, retry_interval_s: float = 5.0, clock=time.monotonic):
        self._opener = opener
        self._retry_interval_s = retry_interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._cam = None
        self._key: tuple[int, int, int] | None = None
        self._failed_at: float | None = None
        self._failure: str = ""
        self.device: str | None = None

    def send(self, frame_nv12: np.ndarray, w: int, h: int, fps: int) -> None:
        cw, ch = w - w % 4, h - h % 4  # the driver needs multiples of 4: crop the odd edge
        if (cw, ch) != (w, h):
            frame_nv12 = _crop_nv12(frame_nv12, w, h, cw, ch)
        key = (cw, ch, fps)
        with self._lock:
            if self._cam is not None and self._key != key:
                self._close_locked()
            if self._cam is None:
                self._open(key)
            try:
                self._cam.send(frame_nv12)
            except Exception as e:
                self._close_locked()
                self._failed_at, self._failure = self._clock(), str(e)
                raise VirtualCamUnavailable(self._failure) from e

    def _open(self, key: tuple[int, int, int]) -> None:
        now = self._clock()
        if self._failed_at is not None and now - self._failed_at < self._retry_interval_s:
            raise VirtualCamUnavailable(self._failure)
        w, h, fps = key
        try:
            cam = self._opener(width=w, height=h, fps=fps)
        except Exception as e:
            self._failed_at, self._failure = now, str(e)
            raise VirtualCamUnavailable(self._failure) from e
        self._cam, self._key, self._failed_at = cam, key, None
        self.device = cam.device
        log.info("virtual camera opened: %s %dx%d @ %d fps", cam.device, w, h, fps)

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        cam, self._cam, self._key, self.device = self._cam, None, None, None
        if cam is not None:
            try:
                cam.close()
            except Exception:
                pass


def _crop_nv12(buf: np.ndarray, w: int, h: int, cw: int, ch: int) -> np.ndarray:
    y = buf[:h, :cw][:ch]
    uv = buf[h:h + h // 2, :cw][:ch // 2]
    return np.ascontiguousarray(np.vstack([y, uv]))
