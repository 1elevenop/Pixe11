import threading
import time

from phonecam.net import PhoneClient
from phonecam.protocol import AudioPacket, VideoPacket
from tools.fake_phone import FakePhone


class Recorder:
    def __init__(self) -> None:
        self.states: list[str] = []
        self.hello: dict | None = None
        self.config: dict | None = None
        self.video: list[VideoPacket] = []
        self.audio: list[AudioPacket] = []
        self.status: list[dict] = []
        self.hello_event = threading.Event()
        self.config_event = threading.Event()
        self.video10 = threading.Event()
        self.raise_on_video = False

    def on_state(self, state: str) -> None:
        self.states.append(state)

    def on_hello(self, msg: dict) -> None:
        self.hello = msg
        self.hello_event.set()

    def on_config(self, msg: dict) -> None:
        self.config = msg
        self.config_event.set()

    def on_video(self, pkt: VideoPacket) -> None:
        self.video.append(pkt)
        if len(self.video) >= 10:
            self.video10.set()
        if self.raise_on_video:
            raise RuntimeError("listener boom")

    def on_audio(self, pkt: AudioPacket) -> None:
        self.audio.append(pkt)

    def on_status(self, msg: dict) -> None:
        self.status.append(msg)


def wait_until(pred, timeout=5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_receives_hello_config_video(fake_phone):
    rec = Recorder()
    client = PhoneClient("127.0.0.1", fake_phone.port, "1234", rec)
    client.start()
    try:
        assert rec.hello_event.wait(5)
        assert rec.config_event.wait(5)
        assert rec.config["width"] == 1280
        assert rec.video10.wait(5)
        assert rec.video[0].keyframe
        assert client.state == "streaming"
        assert rec.states[:2] == ["connecting", "streaming"]
        assert wait_until(lambda: rec.audio and rec.status)
    finally:
        client.stop()
    assert client.state == "stopped"
    assert rec.states[-1] == "stopped"


def test_send_control_reaches_phone(fake_phone):
    rec = Recorder()
    client = PhoneClient("127.0.0.1", fake_phone.port, "1234", rec)
    assert client.send_control({"cmd": "torch", "on": True}) is False  # not streaming yet
    client.start()
    try:
        assert wait_until(lambda: client.state == "streaming")
        assert client.send_control({"cmd": "torch", "on": True}) is True
        assert wait_until(lambda: fake_phone.controls and fake_phone.controls[-1] == {"cmd": "torch", "on": True})
    finally:
        client.stop()


def test_auth_fail_stops_without_retry():
    phone = FakePhone(code="9999")
    phone.start()
    rec = Recorder()
    client = PhoneClient("127.0.0.1", phone.port, "1234", rec)
    client.start()
    try:
        assert wait_until(lambda: client.state == "auth_failed")
        time.sleep(3)
        assert phone.connections == 1
        assert client.state == "auth_failed"
        assert rec.states == ["connecting", "auth_failed"]
    finally:
        client.stop()
        phone.stop()


def test_reconnects_after_server_restart(fake_phone):
    rec = Recorder()
    client = PhoneClient("127.0.0.1", fake_phone.port, "1234", rec)
    client.start()
    try:
        assert wait_until(lambda: client.state == "streaming")
        fake_phone.stop()
        assert wait_until(lambda: client.state == "reconnecting")
        fake_phone.start()
        assert wait_until(lambda: client.state == "streaming", timeout=5)
        assert rec.states.count("streaming") == 2
    finally:
        client.stop()


def test_stop_returns_promptly_mid_backoff():
    # nothing listens on this port: client sits in reconnecting backoff
    phone = FakePhone()
    phone.start()
    port = phone.port
    phone.stop()
    rec = Recorder()
    client = PhoneClient("127.0.0.1", port, "1234", rec)
    client.start()
    assert wait_until(lambda: client.state == "reconnecting")
    t0 = time.monotonic()
    client.stop()
    assert time.monotonic() - t0 < 2.0
    assert client.state == "stopped"


def test_listener_exception_does_not_kill_reader(fake_phone):
    rec = Recorder()
    rec.raise_on_video = True
    client = PhoneClient("127.0.0.1", fake_phone.port, "1234", rec)
    client.start()
    try:
        assert rec.video10.wait(5)
        assert wait_until(lambda: len(rec.video) >= 20)
        assert client.state == "streaming"
    finally:
        client.stop()
