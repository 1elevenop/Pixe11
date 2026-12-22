"""Usage timer: how long the Pixe11 camera, the phone mic or both have been in use.

"In use" means Pixe11 is delivering it: video into the virtual camera, phone audio into VB-Cable.
(It does not ask whether an app is watching. softcam's connected flag goes off about 0.5 s after the app closes,
but it is also on for an app that only waits for another size, and it does not cover the Windows camera or the mic.)
A session starts when either becomes active and ends when both are inactive; it records whether
the camera, the mic or both were used. The newest HISTORY_MAX sessions are kept, newest first.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable

HISTORY_MAX = 100
MIN_SECONDS = 1.0  # shorter blips are not logged


@dataclass(frozen=True)
class Session:
    start: float      # wall-clock seconds since the epoch
    seconds: float
    camera: bool
    mic: bool

    @property
    def kind(self) -> str:
        return "Camera + mic" if self.camera and self.mic else "Camera" if self.camera else "Mic"


def format_duration(seconds: float) -> str:
    """'0:07', '12:34', '1:02:03'."""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class UsageTimer:
    def __init__(self, history: list[Session] | None = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self._clock, self._wall = clock, wall
        self.history: list[Session] = list(history or [])[:HISTORY_MAX]
        self._started: float | None = None  # monotonic start of the running session
        self._start_wall = 0.0
        self._camera = self._mic = False      # active right now
        self._used_camera = self._used_mic = False  # active at some point in this session

    @property
    def running(self) -> bool:
        return self._started is not None

    @property
    def camera(self) -> bool:
        return self._camera

    @property
    def mic(self) -> bool:
        return self._mic

    def elapsed(self) -> float:
        return 0.0 if self._started is None else self._clock() - self._started

    def update(self, camera: bool, mic: bool) -> Session | None:
        """Feed the current state; returns the session it ended, if any."""
        self._camera, self._mic = bool(camera), bool(mic)
        if camera or mic:
            if self._started is None:
                self._started, self._start_wall = self._clock(), self._wall()
                self._used_camera = self._used_mic = False
            self._used_camera |= self._camera
            self._used_mic |= self._mic
            return None
        return self.stop()

    def stop(self) -> Session | None:
        """End the running session (if any) and log it; returns it when it was long enough."""
        self._camera = self._mic = False
        if self._started is None:
            return None
        seconds = self._clock() - self._started
        self._started = None
        if seconds < MIN_SECONDS:
            return None
        session = Session(self._start_wall, seconds, self._used_camera, self._used_mic)
        self.history.insert(0, session)
        del self.history[HISTORY_MAX:]
        return session


def history_to_json(history: list[Session]) -> str:
    return json.dumps([{"start": s.start, "seconds": round(s.seconds, 1), "camera": s.camera, "mic": s.mic}
                       for s in history[:HISTORY_MAX]])


def history_from_json(text: str) -> list[Session]:
    """Sessions from `history_to_json`; anything unreadable is skipped (an empty list at worst)."""
    try:
        items = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        try:
            out.append(Session(float(item["start"]), float(item["seconds"]), bool(item["camera"]), bool(item["mic"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out[:HISTORY_MAX]
