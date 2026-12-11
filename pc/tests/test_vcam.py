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


def test_size_is_cropped_to_a_multiple_of_four():
    op = Opener()
    out = VirtualCamOutput(opener=op)
    f = np.arange(642 * 362 * 3 // 2, dtype=np.uint32).astype(np.uint8).reshape(362 * 3 // 2, 642)
    out.send(f, 642, 362, 30)
    assert op.cams[0].size == (640, 360)
    sent = op.cams[0].frames[0]
    assert sent.shape == (540, 640)
    assert (sent[:360] == f[:360, :640]).all() and (sent[360:] == f[362:542, :640]).all()


@pytest.mark.vcam
@pytest.mark.skipif(os.environ.get("PHONECAM_VCAM_TEST") != "1",
                    reason="set PHONECAM_VCAM_TEST=1 to open the real Pixe11 camera")
def test_real_pixe11_camera_shows_frames_upright_in_colour():
    import av

    from phonecam.lut import rgb_to_nv12

    rgb = np.zeros((480, 640, 3), np.float32)
    rgb[:240, :, 0] = 1.0  # top half red
    out = VirtualCamOutput()
    import threading
    stop = threading.Event()

    def pump():
        while not stop.is_set():
            out.send(rgb_to_nv12(rgb), 640, 480, 30)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        c = av.open("video=Pixe11", format="dshow")
        try:
            for i, f in enumerate(c.decode(video=0)):
                if i == 5:
                    img = f.to_ndarray(format="rgb24")
                    break
        finally:
            c.close()
        assert out.device == "Pixe11"
        assert img[60, 320, 0] > 200 and img[60, 320, 2] < 60  # top is red
        assert img[420, 320].max() < 60  # bottom is black
    finally:
        stop.set()
        t.join()
        out.close()


def test_pixe11_camera_sends_bgr_decoded_as_bt709(monkeypatch):
    import ctypes

    from phonecam import lut, vcam

    w, h = 64, 32
    got = []

    class FakeDll:
        def scCreateCamera(self, *a):
            return 1

        def scSendFrame(self, handle, ptr):
            got.append(np.frombuffer(ctypes.string_at(ptr, w * h * 3), np.uint8).reshape(h, w, 3).copy())

        def scDeleteCamera(self, handle):
            pass

    monkeypatch.setattr(vcam, "_load_dll", lambda: FakeDll())
    yuv = (81, 90, 240)
    f = np.empty((h * 3 // 2, w), np.uint8)
    f[:h] = yuv[0]
    f[h:] = np.tile(np.array(yuv[1:], np.uint8), (h // 2, w // 2))
    cam = vcam.Pixe11Camera(w, h, 30)
    cam.send(f)
    cam.close()
    want = lut.yuv_to_rgb(*yuv)[::-1] * 255  # BGR
    assert np.abs(got[0][0, 0] - want).max() <= 2, (got[0][0, 0], want)
