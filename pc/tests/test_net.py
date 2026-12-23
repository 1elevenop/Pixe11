import threading
import time

import pytest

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


def old_client(port: int, listener, code: str = "1234") -> PhoneClient:
    """A client that may use the old protocol, as the app does against a phone with Pixe11 0.5."""
    return PhoneClient("127.0.0.1", port, listener, token_for=lambda f: None, code=code, allow_old=True)


def wait_until(pred, timeout=5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_receives_hello_config_video(fake_phone):
    rec = Recorder()
    client = old_client(fake_phone.port, rec)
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
    client = old_client(fake_phone.port, rec)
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
    client = old_client(phone.port, rec)
    client.start()
    try:
        assert wait_until(lambda: client.state == "auth_failed")
        time.sleep(3)
        assert len(phone.auths) == 1
        assert client.state == "auth_failed"
        assert rec.states == ["connecting", "auth_failed"]
    finally:
        client.stop()
        phone.stop()


def test_rate_limited_is_reported_apart_from_a_wrong_code():
    phone = FakePhone(code="9999")
    phone.auth_fail = {"reason": "rate_limited", "retry_after_s": 60}
    phone.start()
    rec = Recorder()
    fails = []
    rec.on_auth_fail = lambda reason, retry, retrying=False: fails.append((reason, retry))
    client = old_client(phone.port, rec)
    client.start()
    try:
        assert wait_until(lambda: client.state == "rate_limited")
        assert rec.states == ["connecting", "rate_limited"]
        assert fails == [("rate_limited", 60)]
        assert len(phone.auths) == 1  # no automatic retry into the lockout
    finally:
        client.stop()
        phone.stop()


@pytest.mark.parametrize("payload,expected", [
    (b'{"reason":"bad_code"}', ("bad_code", None)),
    (b'{"reason":"rate_limited","retry_after_s":30}', ("rate_limited", 30)),
    (b'{"reason":"rate_limited"}', ("rate_limited", None)),
    (b'{"reason":"rate_limited","retry_after_s":true}', ("rate_limited", None)),
    (b"", ("bad_code", None)),
    (b"[1]", ("bad_code", None)),
    (b'{"reason":"rate_limited","retry_after_s":Infinity}', ("rate_limited", None)),
    (b'{"reason":"rate_limited","retry_after_s":NaN}', ("rate_limited", None)),
    (b'{"reason":"rate_limited","retry_after_s":1e999}', ("rate_limited", None)),
    (b'{"reason":"rate_limited","retry_after_s":"30"}', ("rate_limited", None)),
    (b'{"reason":"rate_limited","retry_after_s":1e300}', ("rate_limited", 3600)),
    (b'{"reason":"rate_limited","retry_after_s":1' + b"0" * 400 + b"}", ("rate_limited", 3600)),
    (b'{"reason":"rate_limited","retry_after_s":-5}', ("rate_limited", 1)),
])
def test_auth_fail_payload_parsing(payload, expected):
    from phonecam.net import _auth_fail_info

    assert _auth_fail_info(payload) == expected


def test_reconnects_after_server_restart(fake_phone):
    rec = Recorder()
    client = old_client(fake_phone.port, rec)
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


def test_a_broken_message_reconnects(fake_phone):
    fake_phone.first_hello = b"[" * 100_000 + b"]" * 100_000  # nested too deeply to parse
    rec = Recorder()
    client = old_client(fake_phone.port, rec)
    client.start()
    try:
        assert wait_until(lambda: rec.states.count("streaming") == 2)
        assert rec.states == ["connecting", "streaming", "reconnecting", "streaming"]
        assert rec.hello_event.wait(5)
        assert client._thread.is_alive()
    finally:
        client.stop()


def test_stop_returns_promptly_mid_backoff():
    # nothing listens on this port: client sits in reconnecting backoff
    phone = FakePhone()
    phone.start()
    port = phone.port
    phone.stop()
    rec = Recorder()
    client = old_client(port, rec)
    client.start()
    assert wait_until(lambda: client.state == "reconnecting")
    t0 = time.monotonic()
    client.stop()
    assert time.monotonic() - t0 < 2.0
    assert client.state == "stopped"


def test_listener_exception_does_not_kill_reader(fake_phone):
    rec = Recorder()
    rec.raise_on_video = True
    client = old_client(fake_phone.port, rec)
    client.start()
    try:
        assert rec.video10.wait(5)
        assert wait_until(lambda: len(rec.video) >= 20)
        assert client.state == "streaming"
    finally:
        client.stop()


def test_lockout_while_reconnecting_with_an_accepted_code_is_waited_out(fake_phone):
    rec = Recorder()
    fails = []
    rec.on_auth_fail = lambda reason, retry, retrying=False: fails.append((reason, retry, retrying))
    client = old_client(fake_phone.port, rec)
    client.start()
    try:
        assert wait_until(lambda: client.state == "streaming")
        fake_phone.stop()
        assert wait_until(lambda: client.state == "reconnecting")
        # someone else typed wrong codes meanwhile: the phone is locked for 1 s
        fake_phone.code = "0000"
        fake_phone.auth_fail = {"reason": "rate_limited", "retry_after_s": 1}
        fake_phone.start()
        assert wait_until(lambda: fails, timeout=5)
        assert fails[0] == ("rate_limited", 1, True)
        assert "rate_limited" not in rec.states  # not terminal: still reconnecting
        fake_phone.code = "1234"  # lockout over
        assert wait_until(lambda: client.state == "streaming", timeout=6)
    finally:
        client.stop()


def test_stop_interrupts_a_hanging_connect(monkeypatch):
    import phonecam.net as net

    def never_ready(r, w, x, timeout):  # a SYN that is never answered
        time.sleep(timeout)
        return [], [], []

    monkeypatch.setattr(net.select, "select", never_ready)
    rec = Recorder()
    client = old_client(9, rec)
    client.start()
    time.sleep(0.3)
    t0 = time.monotonic()
    client.stop()
    assert time.monotonic() - t0 < 1.0  # was up to CONNECT_TIMEOUT + 1 s
    assert rec.states == ["connecting", "stopped"]  # nothing after stop() but "stopped"
