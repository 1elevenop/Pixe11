"""Output of NV12 frames to the OBS virtual camera driver via pyvirtualcam."""
from __future__ import annotations

import logging
import time

import numpy as np
import pyvirtualcam

log = logging.getLogger("phonecam.vcam")


class VirtualCamUnavailable(Exception):
    """The virtual camera could not be opened or written to."""


class VirtualCamOutput:
    def __init__(self, opener=pyvirtualcam.Camera, retry_interval_s: float = 5.0,
                 clock=time.monotonic):
        self._opener = opener
        self._retry_interval_s = retry_interval_s
        self._clock = clock
        self._cam = None
        self._key: tuple[int, int, int] | None = None
        self._failed_at: float | None = None
        self._failure: str = ""
        self.device: str | None = None

    def send(self, frame_nv12: np.ndarray, w: int, h: int, fps: int) -> None:
        key = (w, h, fps)
        if self._cam is not None and self._key != key:
            self.close()
        if self._cam is None:
            self._open(key)
        try:
            self._cam.send(frame_nv12)
        except Exception as e:
            self._fail(str(e))
            raise VirtualCamUnavailable(self._failure) from e

    def _open(self, key: tuple[int, int, int]) -> None:
        now = self._clock()
        if self._failed_at is not None and now - self._failed_at < self._retry_interval_s:
            raise VirtualCamUnavailable(self._failure)
        w, h, fps = key
        try:
            cam = self._opener(width=w, height=h, fps=fps,
                               fmt=pyvirtualcam.PixelFormat.NV12, backend="obs")
        except Exception as e:
            self._failed_at, self._failure = now, str(e)
            raise VirtualCamUnavailable(self._failure) from e
        self._cam, self._key, self._failed_at = cam, key, None
        self.device = cam.device
        log.info("virtual camera opened: %s %dx%d @ %d fps", cam.device, w, h, fps)

    def _fail(self, message: str) -> None:
        self.close()
        self._failed_at, self._failure = self._clock(), message

    def close(self) -> None:
        cam, self._cam, self._key, self.device = self._cam, None, None, None
        if cam is not None:
            try:
                cam.close()
            except Exception:
                pass
