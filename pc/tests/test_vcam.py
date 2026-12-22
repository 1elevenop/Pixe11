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
        self.connected = False  # is an app watching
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
    op, clock = Opener(), Clock()
    out = VirtualCamOutput(opener=op, clock=clock)
    out.send(frame(1280, 720), 1280, 720, 30)
    out.send(frame(1280, 720), 1280, 720, 30)
    clock.t = 1.1
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert [c.size for c in op.cams] == [(1280, 720), (1920, 1080)]
    assert op.cams[0].closed == 1
    assert len(op.cams[0].frames) == 2
    assert out.device == "Fake Cam"


def test_fps_change_keeps_the_camera():
    op = Opener()
    out = VirtualCamOutput(opener=op)
    out.send(frame(640, 360), 640, 360, 30)
    out.send(frame(640, 360), 640, 360, 60)
    assert len(op.cams) == 1
    assert len(op.cams[0].frames) == 2


KEPT = "Fake Cam (kept at 1280x720 while an app uses it)"


def watched_720p():
    """An output with a 1280x720 camera that an app watches."""
    op, clock = Opener(), Clock()
    out = VirtualCamOutput(opener=op, clock=clock)
    out.send(frame(1280, 720), 1280, 720, 30)
    op.cams[0].connected = True
    out.send(frame(1280, 720), 1280, 720, 30)
    return out, op, clock


def test_size_is_kept_while_an_app_watches():
    out, op, clock = watched_720p()
    clock.t = 5.0
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert len(op.cams) == 1
    assert op.cams[0].frames[-1].shape == (1080, 1280)
    assert out.device == KEPT
    out.send(frame(1280, 720), 1280, 720, 30)
    assert out.device == "Fake Cam"


def test_a_portrait_picture_gets_black_bars():
    out, op, _clock = watched_720p()
    f = frame(1080, 1920)
    f[:1920], f[1920:] = 200, 128
    out.send(f, 1080, 1920, 30)
    luma = op.cams[0].frames[-1][:720]
    assert (luma[:, 0] == 16).all() and (luma[:, -1] == 16).all()
    assert (luma[:, 640] != 16).all()


def test_new_size_after_the_app_closes():
    out, op, clock = watched_720p()
    out.send(frame(1920, 1080), 1920, 1080, 30)
    op.cams[0].connected = False
    clock.t = 0.9
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert len(op.cams) == 1
    clock.t = 1.1
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert [c.size for c in op.cams] == [(1280, 720), (1920, 1080)]
    assert op.cams[1].frames[-1].shape == (1620, 1920)
    assert out.device == "Fake Cam"


def test_size_survives_close_while_watched():
    out, op, clock = watched_720p()
    out.close()
    out.close()
    clock.t = 30.0
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert [c.size for c in op.cams] == [(1280, 720), (1280, 720)]
    assert out.device == KEPT
    clock.t = 31.1
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert [c.size for c in op.cams] == [(1280, 720), (1280, 720), (1920, 1080)]


def test_size_survives_a_second_close_before_the_app_is_back():
    out, op, clock = watched_720p()
    out.close()
    clock.t = 0.5
    out.send(frame(1920, 1080), 1920, 1080, 30)
    clock.t = 0.6
    out.close()
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert op.cams[-1].size == (1280, 720)


def test_close_after_the_app_left_forgets_the_size():
    out, op, clock = watched_720p()
    op.cams[0].connected = False
    clock.t = 1.1
    out.close()
    out.send(frame(1920, 1080), 1920, 1080, 30)
    assert op.cams[-1].size == (1920, 1080)


def test_refused_reopen_after_own_close_is_quiet():
    op, clock = Opener(), Clock()
    refuse = [0]

    def opener(**kw):
        if refuse[0]:
            refuse[0] -= 1
            raise RuntimeError("in use")
        return op(**kw)

    out = VirtualCamOutput(opener=opener, clock=clock)
    out.send(frame(640, 360), 640, 360, 30)
    out.close()
    refuse[0] = 2
    out.send(frame(640, 360), 640, 360, 30)
    assert out.device is None
    out.send(frame(640, 360), 640, 360, 30)  # too soon to try again
    assert refuse[0] == 1
    clock.t = 0.1
    out.send(frame(640, 360), 640, 360, 30)
    assert out.device is None
    clock.t = 0.2
    out.send(frame(640, 360), 640, 360, 30)
    assert out.device == "Fake Cam"
    assert len(op.cams[-1].frames) == 1


def test_refused_long_after_own_close_is_an_error():
    op, clock = Opener(), Clock()
    refuse = []

    def opener(**kw):
        if refuse:
            raise RuntimeError("in use")
        return op(**kw)

    out = VirtualCamOutput(opener=opener, clock=clock)
    out.send(frame(640, 360), 640, 360, 30)
    out.close()
    refuse.append(True)
    clock.t = 2.1
    with pytest.raises(VirtualCamUnavailable, match="in use"):
        out.send(frame(640, 360), 640, 360, 30)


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


@pytest.mark.parametrize("has_function, answer, want", [(True, True, True), (True, False, False),
                                                      (False, True, False)])
def test_pixe11_camera_reports_a_watching_app(monkeypatch, has_function, answer, want):
    from phonecam import vcam

    class FakeDll:
        def scCreateCamera(self, *a):
            return 1

        def scDeleteCamera(self, handle):
            pass

    if has_function:
        FakeDll.scIsConnected = lambda self, handle: answer
    monkeypatch.setattr(vcam, "_load_dll", lambda: FakeDll())
    cam = vcam.Pixe11Camera(64, 32, 30)
    assert cam.connected is want
    cam.close()
    assert cam.connected is False


@pytest.mark.vcam
@pytest.mark.skipif(os.environ.get("PHONECAM_VCAM_TEST") != "1",
                    reason="set PHONECAM_VCAM_TEST=1 to open the real Pixe11 camera")
def test_real_camera_survives_a_size_change():
    import threading
    import time

    import av

    out = VirtualCamOutput()
    seen: list[tuple[float, int, int, float]] = []  # time, width, height, brightness
    stop = threading.Event()

    def read():
        c = av.open("video=Pixe11", format="dshow", options={"rtbufsize": "200M"})
        try:
            for f in c.decode(video=0):
                seen.append((time.monotonic(), f.width, f.height, float(f.to_ndarray(format="gray").mean())))
                if stop.is_set():
                    break
        finally:
            c.close()

    def pump(w, h, luma, seconds):
        buf = np.full((h * 3 // 2, w), 128, np.uint8)
        buf[:h] = luma
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            out.send(buf, w, h, 30)
            time.sleep(1 / 30)

    reader = threading.Thread(target=read, daemon=True)
    changes = []  # time of the change, the gray level it should show
    try:
        pump(1280, 720, 235, 0.5)
        reader.start()
        pump(1280, 720, 235, 3.0)
        assert seen and seen[-1][3] > 240, "the reader did not get the picture"
        for luma, gray, close in ((180, 191, False), (215, 232, True)):
            if close:
                out.close()
            changes.append((time.monotonic(), gray))
            pump(1920, 1080, luma, 2.5)
            assert out.device == "Pixe11 (kept at 1280x720 while an app uses it)"
    finally:
        stop.set()
        if reader.ident:
            pump(1280, 720, 235, 0.5)
            reader.join(5.0)
        out.close()

    assert {(w, h) for _, w, h, _ in seen} == {(1280, 720)}
    for at, gray in changes:
        back = [t - at for t, _, _, b in seen if t > at and abs(b - gray) < 6]
        assert gray > 150 and back and back[0] < 1.0, (gray, back[:1])
        print(f"picture back after {back[0]:.2f} s")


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
