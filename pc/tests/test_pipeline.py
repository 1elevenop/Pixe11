import os
import threading
import time

import av
import numpy as np
import pytest

import phonecam.pipeline as pipeline_mod
from phonecam.protocol import AudioPacket
from phonecam.pipeline import Pipeline, preview_to_stream
from phonecam.protocol import VideoPacket
from phonecam.transform import nv12_transform
from phonecam.vcam import VirtualCamOutput
from tools.fake_phone import FakePhone


# -- fakes -----------------------------------------------------------------

class FakeCam:
    def __init__(self, width, height, fps, **kw):
        self.size = (width, height)
        self.fps = fps
        self.device = "Fake Cam"
        self.frames: list[np.ndarray] = []

    def send(self, frame):
        self.frames.append(frame)

    def close(self):
        pass


class Opener:
    def __init__(self):
        self.cams: list[FakeCam] = []

    def __call__(self, **kw):
        cam = FakeCam(**kw)
        self.cams.append(cam)
        return cam

    def frame_count(self):
        return sum(len(c.frames) for c in self.cams)


class FakeAudio:
    def __init__(self, ok=True, error=""):
        self.ok, self.error = ok, ""
        self._fail_error = error
        self.pushed = 0
        self.started = self.stopped = 0

    def start(self):
        self.started += 1
        if not self.ok:
            self.error = self._fail_error
        return self.ok

    def push(self, pcm):
        self.pushed += len(pcm)

    def stop(self):
        self.stopped += 1


class Recorder:
    """Collects pipeline callbacks (called from worker threads)."""

    def __init__(self, p: Pipeline):
        self.previews: list[np.ndarray] = []
        self.preview_times: list[float] = []
        self.stats: list[dict] = []
        self.messages: list[str] = []
        self.hellos: list[dict] = []
        self.states: list[str] = []
        p.on_preview = self._preview
        p.on_stats = self.stats.append
        p.on_message = self.messages.append
        p.on_hello = self.hellos.append
        p.on_state = self.states.append

    def _preview(self, img):
        self.previews.append(img)
        self.preview_times.append(time.monotonic())


def wait_for(cond, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


@pytest.fixture
def make_pipeline():
    made: list[Pipeline] = []

    def make(**kw):
        p = Pipeline(**kw)
        made.append(p)
        return p

    yield make
    for p in made:
        p.disconnect()


# -- end to end against the fake phone -------------------------------------

def test_pipeline_end_to_end(fake_phone, make_pipeline):
    opener = Opener()
    audio = FakeAudio()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=audio)
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)

    assert wait_for(lambda: opener.frame_count() >= 30, 3.0), opener.frame_count()
    assert opener.cams[0].size == (1280, 720)
    assert opener.cams[0].frames[0].shape == (720 * 3 // 2, 1280)
    assert wait_for(lambda: any(s["fps"] >= 20 for s in rec.stats), 3.0), rec.stats
    assert wait_for(lambda: "battery" in rec.stats[-1], 3.0)  # first STATUS comes after ~1 s
    s = rec.stats[-1]
    assert s["mbps"] > 0
    assert isinstance(s["hw"], bool)
    assert s["vcam"] == "Fake Cam"
    assert s["audio"] == "CABLE Output (VB-Audio Virtual Cable)"  # the mic apps must pick
    assert s["battery"] == 80 and s["charging"] is True and s["temp_c"] == 30.0
    assert rec.hellos and rec.hellos[0]["cameras"][0]["id"] == "0"
    assert "streaming" in rec.states
    assert audio.started == 1 and audio.pushed > 0

    assert p.send_control({"cmd": "stream", "width": 1920, "height": 1080, "fps": 30,
                           "bitrate_kbps": 8000, "codec": "h264"})
    assert wait_for(lambda: any(c.size == (1920, 1080) and c.frames for c in opener.cams), 5.0)
    big = next(c for c in opener.cams if c.size == (1920, 1080))
    assert big.frames[0].shape == (1080 * 3 // 2, 1920)

    p.disconnect()
    assert audio.stopped == 1
    assert rec.states[-1] == "stopped"


def test_preview_is_rgb_scaled_to_960_wide(fake_phone, make_pipeline):
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: len(rec.previews) >= 3, 3.0)
    img = rec.previews[-1]
    assert img.dtype == np.uint8
    assert img.shape == (540, 960, 3)
    assert img.std() > 0  # the test pattern, not a blank frame


def test_preview_rate_is_capped_at_30fps(make_pipeline):
    phone = FakePhone(width=640, height=360, fps=60)
    phone.start()
    try:
        opener = Opener()
        p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
        rec = Recorder(p)
        p.connect("127.0.0.1", phone.port, phone.code, allow_old=True)
        assert wait_for(lambda: len(rec.previews) >= 5, 3.0)
        start_frames, start_previews = opener.frame_count(), len(rec.previews)
        time.sleep(2.0)
        frames = opener.frame_count() - start_frames
        previews = len(rec.previews) - start_previews
        assert frames > 90  # the vcam gets the full rate
        assert previews <= 63  # 2 s at <= 30 fps, plus scheduling slack
        assert previews >= 40
        assert rec.previews[-1].shape == (360, 640, 3)  # narrower than 960: not scaled
    finally:
        phone.stop()


def test_transform_applies_to_vcam_output(fake_phone, make_pipeline):
    opener = Opener()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    rec = Recorder(p)
    p.set_transform(mirror=True, flip=False, rotate=90)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: opener.frame_count() >= 3, 3.0)
    assert opener.cams[0].size == (720, 1280)
    assert opener.cams[0].frames[0].shape == (1280 * 3 // 2, 720)
    assert wait_for(lambda: rec.previews, 2.0)
    assert rec.previews[-1].shape == (1280, 720, 3)


def test_set_transform_rejects_bad_rotation():
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    with pytest.raises(ValueError):
        p.set_transform(False, False, 45)


def test_vcam_unavailable_reported_once_and_preview_continues(fake_phone, make_pipeline):
    calls = []

    def opener(**kw):
        calls.append(kw)
        raise RuntimeError("camera in use")

    audio = FakeAudio()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener, retry_interval_s=0.0), audio=audio)
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: len(rec.previews) >= 10, 3.0)
    assert len(calls) >= 10  # retried every frame (interval 0) ...
    assert rec.messages.count(next(m for m in rec.messages if "camera in use" in m)) == 1  # ... reported once
    assert wait_for(lambda: rec.stats, 2.0)
    assert rec.stats[-1]["vcam"] == "unavailable: camera in use"
    assert audio.pushed > 0


def test_audio_failure_reported_and_video_continues(fake_phone, make_pipeline):
    opener = Opener()
    audio = FakeAudio(ok=False, error="VB-Cable not found")
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=audio)
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: opener.frame_count() >= 5, 3.0)
    assert "VB-Cable not found" in rec.messages
    assert audio.pushed == 0
    assert wait_for(lambda: rec.stats, 2.0)
    assert rec.stats[-1]["audio"] == "VB-Cable not found"


def test_disconnect_is_idempotent_and_stops_threads(fake_phone, make_pipeline):
    audio = FakeAudio()
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=audio)
    p.disconnect()  # never connected: no-op
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: any(t.name == "phonecam-decode" for t in threading.enumerate()), 1.0)
    p.disconnect()
    p.disconnect()
    names = [t.name for t in threading.enumerate()]
    assert "phonecam-decode" not in names and "phonecam-client" not in names
    assert audio.stopped == 1
    assert p.send_control({"cmd": "keyframe"}) is False


# -- queue overflow, with a stub client and a decoder we can hold ----------

class StubClient:
    instances: list["StubClient"] = []

    def __init__(self, host, port, listener, *, token_for, code="", allow_old=False, paired=False):
        self.listener = listener
        self.sent: list[dict] = []
        self.state = "stopped"
        StubClient.instances.append(self)

    def start(self):
        self.state = "streaming"

    def stop(self):
        self.state = "stopped"

    def send_control(self, cmd):
        self.sent.append(cmd)
        return True


class GatedDecoder:
    """Blocks inside decode() of the packets whose pts is in `hold` until released;
    records everything it is given."""

    def __init__(self, hold=(0,)):
        self.hold = {pts: threading.Event() for pts in hold}
        self.entered = {pts: threading.Event() for pts in hold}
        self.events: list[tuple] = []
        self.hw = False

    def configure(self, codec, width, height):
        self.events.append(("cfg", width, height))

    def decode(self, pkt):
        self.events.append(("pkt", pkt.pts_us, pkt.keyframe))
        if pkt.pts_us in self.hold:
            self.entered[pkt.pts_us].set()
            self.hold[pkt.pts_us].wait(5.0)
        return []

    def release_all(self):
        for ev in self.hold.values():
            ev.set()


def pkt(pts, key=False):
    return VideoPacket(key, pts, b"\x00\x00\x00\x01")


@pytest.fixture
def stub_client(monkeypatch):
    monkeypatch.setattr(pipeline_mod, "PhoneClient", StubClient)
    StubClient.instances.clear()
    return StubClient.instances


CFG_360 = {"codec": "h264", "width": 640, "height": 360, "fps": 30, "bitrate_kbps": 4000}
CFG_720 = {"codec": "h264", "width": 1280, "height": 720, "fps": 30, "bitrate_kbps": 4000}


def test_full_queue_drops_until_keyframe_and_requests_one(stub_client, make_pipeline, monkeypatch):
    monkeypatch.setattr(pipeline_mod, "QUEUE_MAX", 4)
    dec = GatedDecoder(hold=(0, 9))
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio(),
                      decoder_factory=lambda: dec)
    try:
        p.connect("h", 1, "1234")
        client = stub_client[-1]

        p.on_config(CFG_360)
        p.on_video(pkt(0, key=True))
        assert dec.entered[0].wait(2.0)  # decode thread is now stuck on packet 0
        for i in range(1, 5):
            p.on_video(pkt(i))  # queue: 1 2 3 4 (full)
        p.on_config(CFG_720)
        p.on_video(pkt(5))  # overflow: 1-4 dropped, 5 discarded, one keyframe request
        p.on_video(pkt(6))  # still waiting for a keyframe: discarded, no new request
        p.on_video(pkt(7, key=True))  # accepted
        p.on_video(pkt(8))  # accepted
        assert client.sent == [{"cmd": "keyframe"}]

        dec.hold[0].set()
        assert wait_for(lambda: len(dec.events) >= 5, 2.0)
        assert dec.events == [
            ("cfg", 640, 360),
            ("pkt", 0, True),
            ("cfg", 1280, 720),  # the config marker survives the drop and keeps its place
            ("pkt", 7, True),
            ("pkt", 8, False),
        ]

        # A second overflow is a new drop event and requests another keyframe.
        p.on_video(pkt(9, key=True))
        assert dec.entered[9].wait(2.0)
        for i in range(10, 16):
            p.on_video(pkt(i))
        assert client.sent == [{"cmd": "keyframe"}, {"cmd": "keyframe"}]
    finally:
        dec.release_all()


def test_overflow_on_keyframe_keeps_the_keyframe(stub_client, make_pipeline, monkeypatch):
    monkeypatch.setattr(pipeline_mod, "QUEUE_MAX", 4)
    dec = GatedDecoder(hold=(0,))
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio(),
                      decoder_factory=lambda: dec)
    try:
        p.connect("h", 1, "1234")
        client = stub_client[-1]
        p.on_config(CFG_360)
        p.on_video(pkt(0, key=True))
        assert dec.entered[0].wait(2.0)
        for i in range(1, 5):
            p.on_video(pkt(i))
        p.on_video(pkt(5, key=True))  # full, but this one is decodable: keep it, no request needed
        p.on_video(pkt(6))
        assert client.sent == []
        dec.hold[0].set()
        assert wait_for(lambda: len(dec.events) >= 4, 2.0)
        assert [e[1] for e in dec.events if e[0] == "pkt"] == [0, 5, 6]
    finally:
        dec.release_all()


class FrameDecoder(GatedDecoder):
    """A GatedDecoder that returns one small black frame per packet."""

    def decode(self, pkt):
        super().decode(pkt)
        return [av.VideoFrame.from_ndarray(np.full((72, 64), 16, np.uint8), format="nv12")]


def test_backlog_decodes_every_packet_but_outputs_only_the_newest(stub_client, make_pipeline):
    """A Wi-Fi burst is absorbed without a keyframe request: every packet is decoded (the decoder needs
    them all), the stale ones are not sent to the camera."""
    dec = FrameDecoder(hold=(0,))
    opener = Opener()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio(), decoder_factory=lambda: dec)
    try:
        p.connect("h", 1, "1234")
        client = stub_client[-1]
        p.on_config(CFG_360)
        p.on_video(pkt(0, key=True))
        assert dec.entered[0].wait(2.0)
        for i in range(1, 6):
            p.on_video(pkt(i))  # a burst of 5 while packet 0 is still being decoded
        dec.hold[0].set()
        assert wait_for(lambda: len(dec.events) >= 7 and opener.frame_count() >= 2, 2.0)
        time.sleep(0.2)
        assert [e[1] for e in dec.events if e[0] == "pkt"] == [0, 1, 2, 3, 4, 5]  # all decoded
        assert opener.frame_count() == 2  # 4 and 5 once caught up; 0-3 were stale when their decode ended
        assert client.sent == []  # no keyframe request, no freeze
    finally:
        dec.release_all()


def test_config_restating_codec_and_size_keeps_the_decoder_open(stub_client, make_pipeline):
    dec = GatedDecoder(hold=())
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio(),
                      decoder_factory=lambda: dec)
    configs = []
    p.on_stream_config = configs.append
    p.connect("h", 1, "1234")
    p.on_config(CFG_360)
    p.on_config(CFG_360)  # the duplicate CONFIG at connect
    p.on_config(dict(CFG_360, bitrate_kbps=8000))  # bitrate-only change, applied live on the phone
    p.on_config(dict(CFG_360, fps=60))  # fps-only change: the new encoder sends an SPS keyframe
    p.on_video(pkt(1))  # a delta right after a restated CONFIG still reaches the decoder
    p.on_config(CFG_720)  # size change: reopen
    p.on_config(dict(CFG_720, codec="hevc"))  # codec change: reopen
    assert wait_for(lambda: len(dec.events) >= 4, 2.0)
    time.sleep(0.2)
    assert dec.events == [("cfg", 640, 360), ("pkt", 1, False), ("cfg", 1280, 720), ("cfg", 1280, 720)]
    assert configs == [CFG_360, CFG_360, dict(CFG_360, bitrate_kbps=8000), dict(CFG_360, fps=60), CFG_720,
                       dict(CFG_720, codec="hevc")]  # every CONFIG reaches the UI


# -- preview click mapping -------------------------------------------------

@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_preview_to_stream_inverts_the_transform(mirror, flip, rotate):
    w, h = 8, 4
    sx, sy = 5, 1  # a marked pixel in the stream frame
    frame = np.zeros((h * 3 // 2, w), np.uint8)
    frame[sy, sx] = 255
    out, ow, oh = nv12_transform(frame, w, h, mirror, flip, rotate)
    oy, ox = np.argwhere(out[:oh] == 255)[0]
    # centre of the marked pixel, normalized in the displayed (transformed) frame
    x, y = preview_to_stream((ox + 0.5) / ow, (oy + 0.5) / oh, mirror, flip, rotate)
    assert x == pytest.approx((sx + 0.5) / w)
    assert y == pytest.approx((sy + 0.5) / h)


@pytest.mark.vcam
@pytest.mark.skipif(os.environ.get("PHONECAM_VCAM_TEST") != "1",
                    reason="set PHONECAM_VCAM_TEST=1 to open the real OBS virtual camera")
def test_pipeline_feeds_real_obs_vcam(fake_phone, make_pipeline):
    p = make_pipeline(vcam=VirtualCamOutput(), audio=FakeAudio())
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: rec.stats and rec.stats[-1]["fps"] >= 20, 4.0), rec.stats
    assert "OBS" in rec.stats[-1]["vcam"]
    assert rec.messages == []


# -- auto-rotate -------------------------------------------------------------

def test_auto_rotate_combines_phone_rotation_with_manual():
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    p.set_transform(False, False, 90)
    assert p.effective_transform() == (False, False, 90)  # no STATUS yet
    p.on_status({"battery": 50, "rotation": 270})
    assert p.effective_transform() == (False, False, 0)   # auto-rotate is on by default
    p.set_auto_rotate(False)
    assert p.effective_transform() == (False, False, 90)  # manual only
    p.set_auto_rotate(True)
    p.on_status({"battery": 50})                          # old phone: no rotation key = 0
    assert p.effective_transform() == (False, False, 90)


def test_phone_rotation_applies_to_vcam_output(fake_phone, make_pipeline):
    fake_phone.rotation = 90  # held portrait: the PC must turn the landscape stream upright
    opener = Opener()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: any(c.size == (720, 1280) for c in opener.cams), 4.0)
    assert wait_for(lambda: rec.previews and rec.previews[-1].shape == (1280, 720, 3), 2.0)


def test_lut_applies_to_vcam_output_and_can_be_turned_off(fake_phone, make_pipeline):
    from phonecam.lut import Nv12Lut, parse_cube
    from tests.test_lut import INVERT, cube_text

    opener = Opener()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: opener.frame_count() >= 2, 3.0)
    plain = opener.cams[0].frames[-1].copy()
    tables = Nv12Lut(parse_cube(cube_text(2, INVERT))).tables(1.0)
    p.set_colour(tables)
    n = opener.frame_count()
    assert wait_for(lambda: opener.frame_count() >= n + 3, 3.0)
    graded = opener.cams[0].frames[-1]
    assert graded.shape == plain.shape
    h, w = 720, 1280
    expected = tables.apply(plain, w, h)  # testsrc2 is mostly static between frames
    diff = lambda a, b: np.abs(a.astype(int) - b.astype(int))  # noqa: E731
    assert np.median(diff(graded, plain)) > 20
    assert np.median(diff(graded, expected)) <= 2
    p.set_colour(None)
    n = opener.frame_count()
    assert wait_for(lambda: opener.frame_count() >= n + 3, 3.0)
    assert np.median(diff(opener.cams[0].frames[-1], plain)) <= 2


def write_png(path, rgb):
    import av

    c = av.open(str(path), "w", format="image2")
    s = c.add_stream("png")
    s.width, s.height, s.pix_fmt = rgb.shape[1], rgb.shape[0], "rgb24"
    c.mux(s.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")))
    c.mux(s.encode())
    c.close()


def test_image_source_streams_to_vcam_fitted_and_transformed(tmp_path):
    from phonecam.sources import ImageSource

    rgb = np.zeros((600, 802, 3), np.uint8)
    rgb[:300] = (255, 255, 255)  # top half white
    path = tmp_path / "card.png"
    write_png(path, rgb)
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    states = []
    p.on_state = states.append
    p.set_transform(False, True, 0)  # flip: the white half ends up at the bottom
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 3, 3.0)
        cam = opener.cams[0]
        assert cam.size == (800, 600)  # 802 cropped to a multiple of 4
        y = cam.frames[-1][:600]
        assert y[:300].mean() < 40 and y[300:].mean() > 200
        assert "streaming" in states
    finally:
        p.disconnect()
    assert states[-1] == "stopped"


def test_zoom_eases_to_the_slider_and_lands_exactly(monkeypatch):
    monkeypatch.setattr(Pipeline, "ZOOM_TAU", 0.08)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())

    def step(dt):
        p._zoom_at = time.monotonic() - dt
        p._step_zoom()
        return p._zoom[0]

    p.set_zoom(100, 0, 0)
    assert p._zoom == (0.0, 0.0, 0.0)  # not before the next frame
    seen = [step(0.033) for _ in range(30)]
    assert 0 < seen[0] < 50 and seen == sorted(seen)  # moves gradually, never back
    assert seen[-1] == 100.0 and p.zoom_crop(1920, 1080)[2] == 640  # exactly 3x at the end
    p.set_zoom(0, 0, 0)
    assert 0 < step(0.033) < 100
    for _ in range(40):
        step(0.033)
    assert p._zoom == (0.0, 0.0, 0.0) and p.zoom_crop(1920, 1080) is None  # back to 1x: the one-pass path


class WhiteTable:
    """Stands in for lut.NV12Tables: everything white."""

    def apply(self, buf, w, h):
        out = buf.copy()
        out[:h] = 235
        out[h:] = 128
        return out


def test_new_colour_table_fades_in(monkeypatch):
    import av

    from phonecam import gpu

    monkeypatch.setattr(Pipeline, "FADE_S", 0.25)
    monkeypatch.setattr(gpu, "available", lambda: False)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    frame = av.VideoFrame.from_ndarray(np.full((72, 64), 16, np.uint8), format="nv12")  # black 64x48
    p.set_colour(WhiteTable())
    old_and_new = p._fade[:2]
    assert old_and_new[0] is None  # fades from no colour table
    lumas = []
    for t in (0.0, 0.06, 0.125, 0.19, 0.24, 0.26):  # seconds into the fade
        if p._fade is not None:
            p._fade = old_and_new + (time.monotonic() - t,)
        lumas.append(float(p._transformed(frame)[0][:48].mean()))
    assert lumas[0] < 20 and lumas[-1] == 235  # starts at the old picture, ends on the new one
    assert lumas == sorted(lumas) and 60 < lumas[2] < 190  # rises through the middle
    assert p._fade is None  # finished


def test_look_switches_at_once_when_effects_run_on_the_cpu(monkeypatch):
    monkeypatch.setattr(Pipeline, "FADE_S", 0.25)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    p._gpu_used = False
    p.set_look(object())
    assert p._fade is None  # a CPU look would cost twice as much while fading
    p._gpu_used = True
    p.set_look(object())
    assert p._fade is not None


def test_letterbox_bars_frame_the_output():
    from phonecam.pipeline import letterbox_bars, paint_bars

    assert letterbox_bars(1920, 1080, None) is None
    assert letterbox_bars(1920, 1080, 16 / 9) is None  # already that shape
    assert letterbox_bars(1920, 1080, 21 / 9) == ("rows", 128, 822)  # bars above and below
    assert letterbox_bars(1920, 1080, 1.0) == ("cols", 420, 1080)  # a centred square
    assert letterbox_bars(1080, 1920, 9 / 16) is None
    buf = np.full((1080 * 3 // 2, 1920), 200, np.uint8)
    paint_bars(buf, 1920, 1080, ("cols", 420, 1080))
    y, uv = buf[:1080], buf[1080:]
    assert (y[:, :420] == 16).all() and (y[:, 1500:] == 16).all() and (y[:, 420:1500] == 200).all()
    assert (uv[:, :420] == 128).all() and (uv[:, 1500:] == 128).all() and (uv[:, 420:1500] == 200).all()


def test_aspect_bars_go_on_after_the_effects_and_taps_on_them_are_off_picture(tmp_path):
    from phonecam.sources import ImageSource

    path = tmp_path / "grey.png"
    write_png(path, np.full((480, 640, 3), 180, np.uint8))
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    p.set_aspect(1.0)
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 2, 3.0)
        y = opener.cams[0].frames[-1][:480]
        assert opener.cams[0].size == (640, 480)  # the camera keeps its size
        assert (y[:, :80] == 16).all() and (y[:, 560:] == 16).all() and y[:, 80:560].mean() > 150
        assert not p.visible(0.05, 0.5) and p.visible(0.5, 0.5)
        p.set_aspect(None)
        assert wait_for(lambda: opener.cams[0].frames[-1][:480, :80].mean() > 150, 2.0)
        assert p.visible(0.05, 0.5)
    finally:
        p.disconnect()


def test_ascii_runs_after_the_effects_and_the_bars_stay_black(tmp_path, monkeypatch):
    """ASCII on a paper background (Typewriter-like) with a square aspect: the picture is text on paper,
    the bars are exactly black (Y 16, UV 128), and switching it off brings the picture back."""
    import os
    from PySide6.QtWidgets import QApplication
    from phonecam import ascii_fx
    from phonecam.effects import Adjustments
    from phonecam.sources import ImageSource

    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    _app = QApplication.instance() or QApplication([])  # the glyph atlas is drawn with Qt
    path = tmp_path / "grey.png"
    write_png(path, np.full((480, 640, 3), 180, np.uint8))
    adj = Adjustments(ascii=1, ascii_colour=ascii_fx.ONE, ascii_fg=ascii_fx.fg_value(0x1A1A1A),
                      ascii_background=ascii_fx.CUSTOM_BG, ascii_bg=0xF4F1E8, ascii_invert=1)
    renderer = ascii_fx.AsciiRenderer(ascii_fx.params(adj))
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    p.set_ascii(renderer)
    p.set_aspect(1.0)
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 2, 3.0)
        out = opener.cams[0].frames[-1]
        y, uv = out[:480], out[480:]
        assert (y[:, :80] == 16).all() and (y[:, 560:] == 16).all()
        assert (uv[:, :80] == 128).all() and (uv[:, 560:] == 128).all()
        paper = ascii_fx.yuv_of(0xF4F1E8)[0]
        assert (y[:, 80:560] <= paper).all() and (y[:, 80:560] == paper).mean() > 0.5  # mostly paper, some ink
        assert (y[:, 80:560] < paper - 40).any()
        p.set_ascii(None)
        assert wait_for(lambda: (opener.cams[0].frames[-1][:480, 80:560] < 200).all(), 2.0)  # the grey again
    finally:
        p.disconnect()


def test_video_file_streams_changing_frames_to_vcam(tmp_path):
    from phonecam.sources import ImageSource
    from tests.test_sources import write_clip

    path = tmp_path / "ramp.mp4"
    write_clip(path, [20, 230] * 10, codec="mpeg4", fmt="mp4", pix_fmt="yuv420p", rate=20)
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 12, 3.0)
        cam = opener.cams[0]
        assert cam.size == (64, 48)
        means = {round(float(f[:48].mean()) / 50) for f in cam.frames[-8:]}
        assert len(means) == 2  # dark and light frames alternate: the video plays
    finally:
        p.disconnect()


def test_bad_image_reports_source_failed(tmp_path):
    from phonecam.sources import ImageSource

    bad = tmp_path / "not-an-image.png"
    bad.write_bytes(b"nope")
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    states, messages = [], []
    p.on_state, p.on_message = states.append, messages.append
    try:
        p.start_source(ImageSource(str(bad)))
        assert wait_for(lambda: "source_failed" in states, 3.0)
        assert "cannot open not-an-image.png" in messages[-1]
    finally:
        p.disconnect()


def test_vcam_switch_stops_sending_and_reports_off(tmp_path):
    from phonecam.sources import ImageSource

    path = tmp_path / "card.png"
    write_png(path, np.full((360, 640, 3), 128, np.uint8))
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    stats = []
    p.on_stats = stats.append
    try:
        p.set_vcam_enabled(False)
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: stats, 3.0)
        assert opener.frame_count() == 0 and stats[-1]["vcam"] == "off"
        assert stats[-1]["source"] == "Image"
        p.set_vcam_enabled(True)
        assert wait_for(lambda: opener.frame_count() >= 2, 3.0)
        p.set_vcam_enabled(False)
        n = opener.frame_count()
        time.sleep(0.3)
        assert opener.frame_count() <= n + 1
    finally:
        p.disconnect()


def test_effects_change_what_the_virtual_camera_receives(tmp_path):
    from phonecam.effects import Adjustments, bake
    from phonecam.sources import ImageSource

    rgb = np.full((240, 320, 3), 90, np.uint8)
    path = tmp_path / "grey.png"
    write_png(path, rgb)
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 2, 3.0)
        before = opener.cams[0].frames[-1][:240].mean()
        p.set_colour(bake(Adjustments(exposure=1.0)))
        n = opener.frame_count()
        assert wait_for(lambda: opener.frame_count() >= n + 2, 3.0)
        assert opener.cams[0].frames[-1][:240].mean() > before + 20
        p.set_colour(None)
        n = opener.frame_count()
        assert wait_for(lambda: opener.frame_count() >= n + 2, 3.0)
        assert abs(opener.cams[0].frames[-1][:240].mean() - before) < 2
    finally:
        p.disconnect()


# -- colour standard: the pipeline's NV12 is BT.709 limited range (lut.py) ---

RED = (200, 40, 90)


def test_image_source_converts_rgb_to_bt709(tmp_path):
    from phonecam import lut
    from phonecam.sources import ImageSource

    path = tmp_path / "red.png"
    write_png(path, np.full((64, 64, 3), RED, np.uint8))
    src = ImageSource(str(path))
    src.open()
    nv12 = src.read().to_ndarray()
    want = lut.rgb_to_yuv(np.array(RED, np.float32) / 255)
    got = np.array([nv12[0, 0], nv12[64, 0], nv12[64, 1]], np.float32)
    assert np.abs(got - want).max() <= 1.5, (got, want)


def test_preview_decodes_bt709(tmp_path):
    from phonecam import lut
    from phonecam.sources import ImageSource

    path = tmp_path / "red.png"
    write_png(path, np.full((64, 64, 3), RED, np.uint8))
    opener = Opener()
    p = Pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    p.set_transform(True, False, 0)  # untagged NV12 buffer, like every phone frame
    previews = []
    p.on_preview = previews.append
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: previews and opener.frame_count() >= 1, 3.0)
    finally:
        p.disconnect()
    nv12 = opener.cams[0].frames[0]
    want = lut.yuv_to_rgb(nv12[32, 32], nv12[64 + 16, 32], nv12[64 + 16, 33]) * 255
    got = previews[0][32, 32].astype(np.float32)
    assert np.abs(got - want).max() <= 4, (got, want)  # swscale rounds less exactly than lut


def test_vcam_switch_drives_both_cameras(tmp_path):
    from phonecam.sources import ImageSource
    from phonecam.vcam import VirtualCamOutputs

    class FakeMF:  # stands in for MFOutput
        device = "Pixe11 (Windows camera)"

        def __init__(self):
            self.frames = self.closed = 0

        def send(self, frame, w, h, fps):
            self.frames += 1

        def close(self):
            self.closed += 1

    path = tmp_path / "card.png"
    write_png(path, np.full((360, 640, 3), 128, np.uint8))
    opener, mf = Opener(), FakeMF()
    p = Pipeline(vcam=VirtualCamOutputs([VirtualCamOutput(opener=opener), mf]), audio=FakeAudio())
    try:
        p.start_source(ImageSource(str(path)))
        assert wait_for(lambda: opener.frame_count() >= 2 and mf.frames >= 2, 3.0)
        p.set_vcam_enabled(False)
        assert mf.closed >= 1
        n_ds, n_mf = opener.frame_count(), mf.frames
        time.sleep(0.3)
        assert opener.frame_count() <= n_ds + 1 and mf.frames <= n_mf + 1
        p.set_vcam_enabled(True)
        assert wait_for(lambda: opener.frame_count() >= n_ds + 2 and mf.frames >= n_mf + 2, 3.0)
    finally:
        p.disconnect()


def test_capped_size_keeps_the_aspect_and_even_sides():
    from phonecam.pipeline import capped_size

    assert capped_size(1920, 1080, 720) == (1280, 720)
    assert capped_size(1080, 1920, 720) == (720, 1280)  # upright phone
    assert capped_size(3840, 2160, 720) == (1280, 720)
    assert capped_size(1280, 720, 720) == (1280, 720)  # already fits
    assert capped_size(1920, 1080, None) == (1920, 1080)


def test_nv12_zoom_scales_a_whole_frame_to_the_capped_size():
    from phonecam.pipeline import nv12_zoom

    w, h = 64, 36
    buf = np.full((h * 3 // 2, w), 128, np.uint8)
    buf[:h] = 200
    out = nv12_zoom(buf, w, h, (0, 0, w, h), (32, 18))
    assert out.shape == (27, 32)
    assert abs(int(out[:18].mean()) - 200) <= 1 and abs(int(out[18:].mean()) - 128) <= 1


class CountingVcam:
    """A virtual camera output that counts close() calls."""

    device = "Counting Cam"

    def __init__(self):
        self.closed = 0

    def send(self, buf, w, h, fps):
        pass

    def close(self):
        self.closed += 1


def test_phone_camera_off_releases_vcam_once_and_reports_it(stub_client, make_pipeline):
    """STATUS video=false / audio=false (the phone's card 02): the virtual camera is closed once,
    not left on a frozen frame, and the stats say what the phone is not sending."""
    cam = CountingVcam()
    p = make_pipeline(vcam=cam, audio=FakeAudio(), decoder_factory=lambda: GatedDecoder(hold=()))
    rec = Recorder(p)
    p.connect("h", 1, "1234")
    p.on_status({"battery": 50, "video": False, "audio": False})
    p.on_status({"battery": 50, "video": False, "audio": False})  # still off: no second close
    assert wait_for(lambda: cam.closed == 1 and rec.stats, 3.0)
    s = rec.stats[-1]
    assert s["phone_video"] is False and s["phone_audio"] is False
    assert s["vcam"] == "no video (phone camera off)"
    assert s["audio"] == "off on the phone"
    assert cam.closed == 1

    p.on_status({"battery": 50})  # both back on (keys omitted)
    n = len(rec.stats)
    assert wait_for(lambda: len(rec.stats) > n, 3.0)
    s = rec.stats[-1]
    assert s["phone_video"] is True and s["phone_audio"] is True
    assert s["vcam"] == "Counting Cam"
    p.on_status({"battery": 50, "video": False})  # off again: closed again
    assert wait_for(lambda: cam.closed == 2, 3.0)


def test_vcam_reopens_when_phone_video_comes_back(fake_phone, make_pipeline):
    """After a STATUS video=false closed the virtual camera, the next decoded frame reopens it."""
    opener = Opener()
    p = make_pipeline(vcam=VirtualCamOutput(opener=opener), audio=FakeAudio())
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: opener.frame_count() >= 5, 3.0)
    p.on_status({"battery": 50, "video": False})  # the fake phone keeps streaming; its next STATUS has no key
    assert wait_for(lambda: len(opener.cams) == 2 and opener.cams[1].frames, 3.0), len(opener.cams)


class FakeRecorder:
    def __init__(self):
        self.frames, self.audio = [], 0

    def add_frame(self, buf, w, h):
        self.frames.append((buf.shape, w, h))

    def add_audio(self, pcm):
        self.audio += len(pcm)


def test_photo_and_recorder_get_the_output_frames(fake_phone, make_pipeline):
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    rec, photos = FakeRecorder(), []
    p.set_recorder(rec)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: len(rec.frames) >= 5 and rec.audio > 0, 3.0)
    p.take_photo(lambda buf, w, h: photos.append((buf, w, h)))
    assert wait_for(lambda: photos, 2.0)
    buf, w, h = photos[0]
    assert buf.shape == (h * 3 // 2, w) and (w, h) == p.output_size and buf.flags.owndata  # a copy of its own
    time.sleep(0.2)
    assert len(photos) == 1  # one frame per request
    p.set_recorder(None)
    n = len(rec.frames)
    time.sleep(0.3)
    assert len(rec.frames) == n


def test_overlays_go_on_after_the_mirror_and_before_the_aspect_bars(tmp_path):
    from phonecam.overlay import Layer, OverlayStack
    from test_overlay import write_png

    rgba = np.zeros((20, 40, 4), np.uint8)
    rgba[...] = (255, 0, 0, 255)
    stack = OverlayStack()
    stack.set_layers([Layer(write_png(tmp_path / "red.png", rgba), anchor=0, size=25, margin=0)])
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    p.set_overlays(stack)
    p.set_transform(True, False, 0)  # Mirror on: the overlay is not mirrored
    img = np.zeros((360, 640, 3), np.uint8)
    img[:, 320:] = 255  # right half white, so mirroring shows on the picture
    buf, w, h, _changed = p._transformed(av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="nv12"))
    assert (w, h) == (640, 360)
    assert buf[20, 40] == 63  # red layer at the top left, where it was put
    assert buf[200, 40] > 200 and buf[200, 600] < 30  # the picture itself is mirrored
    stack.close()


def test_a_layer_under_the_effects_gets_the_colour_table(tmp_path, monkeypatch):
    from phonecam import gpu
    from phonecam.overlay import Layer, OverlayStack
    from test_overlay import write_png

    monkeypatch.setattr(gpu, "available", lambda: False)
    rgba = np.zeros((20, 40, 4), np.uint8)
    rgba[...] = (255, 0, 0, 255)
    red = write_png(tmp_path / "red.png", rgba)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    frame = av.VideoFrame.from_ndarray(np.zeros((360, 640, 3), np.uint8), format="rgb24").reformat(format="nv12")
    p.set_colour(WhiteTable())
    stack = OverlayStack()
    p.set_overlays(stack)
    stack.set_layers([Layer(red, anchor=0, size=25, margin=0)])
    assert p._transformed(frame)[0][20, 40] == 63  # on top: red stays red
    stack.set_layers([Layer(red, anchor=0, size=25, margin=0, under=True)])
    assert p._transformed(frame)[0][20, 40] == 235  # under: the table paints it white like the rest
    stack.close()


def test_peaking_tints_only_the_preview():
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    got = []
    p.on_preview = got.append
    p._call = lambda fn, *a: fn(*a)
    img = np.zeros((360, 640, 3), np.uint8)
    img[:, 320:] = 255
    frame = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="nv12")
    out = p._transformed(frame)
    p._preview(frame, out)
    p.set_peaking((0, 0, 255))
    p._preview(frame, out)
    assert not (got[0] == (0, 0, 255)).all(-1).any()
    assert (got[1][:, 319:321] == (0, 0, 255)).all()  # the edge, tinted
    assert (got[1][:, :300] == got[0][:, :300]).all()
    p.set_peaking(None)
    p._preview(frame, out)
    assert (got[2] == got[0]).all()


# -- noise removal (voice.py) ----------------------------------------------------------------------

class HalfCleaner:
    """Cleaned = half as loud; keeps nothing back."""
    fail = False

    def reset(self): ...

    def process(self, pcm, strength):
        if HalfCleaner.fail:
            raise RuntimeError("boom")
        return (np.frombuffer(pcm, np.int16) // 2).tobytes()

    def flush(self, strength):
        return b""


class SoundLog:
    def __init__(self):
        self.pcm = b""

    def add_audio(self, pcm):
        self.pcm += pcm


def voice_pipeline(make_pipeline):
    audio = FakeAudio()
    heard = []
    audio.push = heard.append
    p = make_pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=audio)
    p._voice._factory = HalfCleaner
    p._audio_ok = True
    HalfCleaner.fail = False
    return p, heard


def test_cleaned_sound_reaches_the_cable_and_the_recorder(make_pipeline):
    from phonecam.voice import DELAY
    p, heard = voice_pipeline(make_pipeline)
    loud = np.full(480, 1000, np.int16).tobytes()
    half = np.full(480, 500, np.int16).tobytes()
    p.on_audio(AudioPacket(0, loud))
    assert heard == [loud]  # off: as it came
    p.set_voice(True, 0.8)
    p.on_audio(AudioPacket(0, loud))
    assert wait_for(lambda: p._voice.active, 5)
    heard.clear()
    rec = SoundLog()
    p.set_recorder(rec)
    for _ in range(10):
        p.on_audio(AudioPacket(0, loud))
    assert wait_for(lambda: len(heard) == 10, 5)
    assert set(heard) == {half}
    # what the recorder gets first was said DELAY before the recording began: left out, so it stays in sync
    assert rec.pcm == half * (10 - DELAY // 480)
    p.set_recorder(None)
    p.on_audio(AudioPacket(0, loud))
    assert len(rec.pcm) == 960 * 7


def test_reconnect_tries_noise_removal_again(fake_phone, make_pipeline):
    p, _ = voice_pipeline(make_pipeline)
    rec = Recorder(p)
    HalfCleaner.fail = True
    p.set_voice(True, 0.8)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    pcm = np.full(480, 1000, np.int16).tobytes()
    p.on_audio(AudioPacket(0, pcm))
    assert wait_for(lambda: p._voice.active or p._voice.problem, 5)
    p.on_audio(AudioPacket(0, pcm))
    assert wait_for(lambda: rec.stats and rec.stats[-1]["voice_problem"], 5)
    assert rec.stats[-1]["voice_problem"] == "Noise removal stopped: the model failed"
    HalfCleaner.fail = False
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    p.on_audio(AudioPacket(0, pcm))
    assert wait_for(lambda: p._voice.active, 5)
    assert wait_for(lambda: rec.stats[-1]["voice_problem"] == "", 5)
    p.disconnect()
    assert "phonecam-voice" not in [t.name for t in threading.enumerate()]


def test_automatic_reconnect_starts_noise_removal_afresh(fake_phone, make_pipeline):
    """The client reconnects by itself, without Pipeline.connect: old sound must not come out afterwards."""
    p, heard = voice_pipeline(make_pipeline)
    p.set_voice(True, 0.8)
    rec = Recorder(p)
    p.connect("127.0.0.1", fake_phone.port, fake_phone.code, allow_old=True)
    assert wait_for(lambda: "streaming" in rec.states, 5)
    resets = []
    reset = p._voice.reset
    p._voice.reset = lambda: (resets.append(threading.current_thread().name), reset())
    with p._voice._cond:
        p._voice._problem = "Noise removal stopped: this PC is too slow"
    fake_phone._session.close()  # the connection drops
    assert wait_for(lambda: rec.states.count("streaming") == 2, 8)
    assert resets == ["phonecam-client"]  # on the network thread, before any new sound
    assert p._voice.problem == ""
