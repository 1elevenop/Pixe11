import os

import numpy as np
import pytest

from phonecam.vcam import VirtualCamOutput, VirtualCamUnavailable


class FakeCam:
    def __init__(self, log, **kw):
        self.log, self.size, self.fps, self.kw = log, (kw["width"], kw["height"]), kw["fps"], kw
        self.device = "Fake Cam"
        self.frames = []
        self.closed = 0
        self.fail_send = False
        log.append(self)

    def send(self, frame):
        if self.fail_send:
            raise RuntimeError("driver gone")
        self.frames.append(frame)

    def close(self):
        self.closed += 1


class Opener:
    def __init__(self):
        self.cams = []

    def __call__(self, **kw):
        return FakeCam(self.cams, **kw)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def frame(w, h):
    return np.zeros((h * 3 // 2, w), np.uint8)


def test_output_reopens_on_size_change():
    op = Opener()
    out = VirtualCamOutput(opener=op)
    out.send(frame(1280, 720), 1280, 720, 30)
    out.send(frame(1280, 720), 1280, 720, 30)
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert [c.size for c in op.cams] == [(1280, 720), (1920, 1080)]
    assert op.cams[0].closed == 1
    assert len(op.cams[0].frames) == 2
    assert out.device == "Fake Cam"
    assert op.cams[0].kw["backend"] == "obs"
    import pyvirtualcam
    assert op.cams[0].kw["fmt"] == pyvirtualcam.PixelFormat.NV12


def test_reopens_on_fps_change():
    op = Opener()
    out = VirtualCamOutput(opener=op)
    out.send(frame(640, 360), 640, 360, 30)
    out.send(frame(640, 360), 640, 360, 60)
    assert [c.fps for c in op.cams] == [30, 60]


def test_unavailable_vcam_does_not_stop_pipeline():
    calls = []
    clock = Clock()

    def opener(**kw):
        calls.append(kw)
        raise RuntimeError("in use")

    out = VirtualCamOutput(opener=opener, clock=clock)
    f = frame(640, 360)
    with pytest.raises(VirtualCamUnavailable, match="in use"):
        out.send(f, 640, 360, 30)
    clock.t = 2.0
    with pytest.raises(VirtualCamUnavailable, match="in use"):
        out.send(f, 640, 360, 30)
    assert len(calls) == 1  # within 5 s: opener not called again
    clock.t = 5.1
    with pytest.raises(VirtualCamUnavailable):
        out.send(f, 640, 360, 30)
    assert len(calls) == 2
    assert out.device is None


def test_recovers_after_unavailable():
    clock = Clock()
    state = {"fail": True}
    op = Opener()

    def opener(**kw):
        if state["fail"]:
            raise RuntimeError("in use")
        return op(**kw)

    out = VirtualCamOutput(opener=opener, clock=clock)
    with pytest.raises(VirtualCamUnavailable):
        out.send(frame(640, 360), 640, 360, 30)
    state["fail"] = False
    clock.t = 6.0
    out.send(frame(640, 360), 640, 360, 30)
    assert len(op.cams[0].frames) == 1


def test_send_failure_closes_and_marks_unavailable():
    op = Opener()
    clock = Clock()
    out = VirtualCamOutput(opener=op, clock=clock)
    out.send(frame(640, 360), 640, 360, 30)
    op.cams[0].fail_send = True
    with pytest.raises(VirtualCamUnavailable, match="driver gone"):
        out.send(frame(640, 360), 640, 360, 30)
    assert op.cams[0].closed == 1
    assert out.device is None
    clock.t = 6.0
    out.send(frame(640, 360), 640, 360, 30)
    assert len(op.cams) == 2


def test_close_is_idempotent():
    op = Opener()
    out = VirtualCamOutput(opener=op)
    out.send(frame(640, 360), 640, 360, 30)
    out.close()
    out.close()
    assert op.cams[0].closed == 1
    assert out.device is None


@pytest.mark.vcam
@pytest.mark.skipif(os.environ.get("PHONECAM_VCAM_TEST") != "1",
                    reason="set PHONECAM_VCAM_TEST=1 to open the real OBS virtual camera")
def test_real_obs_vcam_opens():
    out = VirtualCamOutput()
    try:
        out.send(frame(1280, 720), 1280, 720, 30)
        assert out.device
    finally:
        out.close()
