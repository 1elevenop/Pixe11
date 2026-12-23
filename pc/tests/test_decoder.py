import threading
import time

import pytest

from phonecam.decoder import Decoder
from phonecam.net import PhoneClient
from phonecam.protocol import VideoPacket


class _Collector:
    """Listener that records CONFIG messages and video packets from a real PhoneClient."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.configs: list[dict] = []
        self.config_at: list[int] = []  # packets received before each CONFIG
        self.packets: list[VideoPacket] = []

    def on_state(self, state): ...
    def on_hello(self, msg): ...
    def on_audio(self, pkt): ...
    def on_status(self, msg): ...

    def on_config(self, msg):
        with self.lock:
            self.configs.append(msg)
            self.config_at.append(len(self.packets))

    def on_video(self, pkt):
        with self.lock:
            self.packets.append(pkt)

    def snapshot(self):
        with self.lock:
            return list(self.configs), list(self.packets)


def _wait(cond, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def capture(fake_phone):
    col = _Collector()
    client = PhoneClient("127.0.0.1", fake_phone.port, col, token_for=lambda f: None,
                         code=fake_phone.code, allow_old=True)
    client.start()
    try:
        yield col, client
    finally:
        client.stop()


def _decode_all(dec, packets):
    frames = []
    for p in packets:
        frames.extend(dec.decode(p))
    return frames


def test_decodes_to_nv12_frames(capture):
    col, _ = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 20)
    configs, packets = col.snapshot()
    dec = Decoder()
    dec.configure(configs[0]["codec"], configs[0]["width"], configs[0]["height"])
    frames = _decode_all(dec, packets)
    assert len(frames) >= len(packets) - 2
    for f in frames:
        assert (f.width, f.height) == (1280, 720)
        assert f.format.name == "nv12"
        assert f.to_ndarray().shape == (720 * 3 // 2, 1280)


def test_drops_until_keyframe(capture):
    col, _ = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 20)
    configs, packets = col.snapshot()
    assert packets[0].keyframe
    dec = Decoder()
    dec.configure("h264", 1280, 720)
    # Start mid-stream: skip the leading keyframe, feed only non-key packets.
    leading = [p for p in packets[1:] if not p.keyframe][:5]
    assert leading
    assert _decode_all(dec, leading) == []
    # A later keyframe (or the original one) restarts decoding.
    assert len(dec.decode(packets[0])) >= 1


def test_corrupt_packet_never_raises_and_requires_keyframe(capture):
    col, _ = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 10)
    _, packets = col.snapshot()
    dec = Decoder()
    dec.configure("h264", 1280, 720)
    assert len(dec.decode(packets[0])) >= 1
    garbage = VideoPacket(keyframe=False, pts_us=1, data=b"\x00\x00\x01\xff\xff\xff\xff\xff")
    assert dec.decode(garbage) == []
    # Following delta frames are dropped until the next keyframe.
    assert dec.decode(packets[1]) == []
    assert len(dec.decode(packets[0])) >= 1


def test_unknown_codec_raises_value_error():
    with pytest.raises(ValueError):
        Decoder().configure("vp9", 640, 480)


def test_decode_before_configure_returns_empty():
    assert Decoder().decode(VideoPacket(keyframe=True, pts_us=0, data=b"\x00\x00\x01")) == []


def test_reconfigure_changes_size(capture):
    col, client = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 5)
    dec = Decoder()
    dec.configure("h264", 1280, 720)
    assert client.send_control(
        {"cmd": "stream", "width": 1920, "height": 1080, "fps": 30, "bitrate_kbps": 8000, "codec": "h264"}
    )
    assert _wait(lambda: len(col.snapshot()[0]) >= 2)
    configs, _ = col.snapshot()
    new = configs[-1]
    assert (new["width"], new["height"]) == (1920, 1080)
    dec.configure(new["codec"], new["width"], new["height"])
    start = col.config_at[-1]  # video that follows the CONFIG, as the real pipeline sees it
    assert _wait(lambda: len(col.snapshot()[1]) >= start + 15)
    _, packets = col.snapshot()
    frames = _decode_all(dec, packets[start:])
    # Old-size packets still in flight right after CONFIG may precede the new keyframe.
    big = [f for f in frames if f.height == 1080]
    assert big
    assert all((f.width, f.height) == (1920, 1080) and f.format.name == "nv12" for f in big)


def test_falls_back_to_software_when_hw_unavailable(capture, monkeypatch):
    monkeypatch.setattr("phonecam.decoder._HW_DEVICE", "no-such-device")
    col, _ = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 10)
    _, packets = col.snapshot()
    dec = Decoder()
    dec.configure("h264", 1280, 720)
    assert dec.hw is False
    frames = _decode_all(dec, packets)
    assert len(frames) >= len(packets) - 2
    assert all(f.format.name == "nv12" and (f.width, f.height) == (1280, 720) for f in frames)


def test_hw_failure_fallback_keeps_decoding_following_deltas(capture):
    col, _ = capture
    assert _wait(lambda: len(col.snapshot()[1]) >= 10)
    _, packets = col.snapshot()
    assert packets[0].keyframe and not packets[1].keyframe

    class _FailingCtx:
        def decode(self, packet):
            raise RuntimeError("simulated hw decode failure")

    dec = Decoder()
    dec.configure("h264", 1280, 720)
    dec._ctx = _FailingCtx()  # hw context that dies on the first packet
    dec._hw = True
    assert len(dec.decode(packets[0])) >= 1  # keyframe retried on software
    assert dec.hw is False
    frames = _decode_all(dec, packets[1:8])
    assert len(frames) >= 6  # deltas must not be dropped waiting for another keyframe
