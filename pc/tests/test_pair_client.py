"""Pairing with a fake phone: by QR code, by numbers, and everything that must end without a pairing."""
import logging
import select
import socket
import ssl
import threading
import time
from pathlib import Path

import pytest

from phonecam import net, pair_client, pairing, secure
from phonecam.net import PhoneClient
from phonecam.pair_client import PairError, pair_digits, pair_qr
from phonecam.paired import PairedPhones
from tools.fake_phone import FakePhone

from tests.test_net import Recorder, wait_until

SECRET = bytes(range(16))
OTHER_CERT = Path(__file__).parent / "data" / "test-phone-2.pem"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(pair_client, "RETRY_S", 0.05)


@pytest.fixture
def phone():
    """A phone with "Pair a PC" open."""
    phone = FakePhone(tls=True)
    phone.window.set()
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()


class Talk:
    """A pairing on a thread, as the window runs it."""

    def __init__(self, how: str, port: int, secret: bytes = SECRET, **options) -> None:
        self.cancel, self.confirmed = threading.Event(), threading.Event()
        self.shown: list[tuple[str, str]] = []
        self.result = self.error = None
        if how == "qr":
            self._call = lambda: pair_qr("127.0.0.1", port, secret, "Desk PC", self.cancel, **options)
        else:
            self._call = lambda: pair_digits("127.0.0.1", port, "Desk PC", lambda *a: self.shown.append(a),
                                             self.confirmed, self.cancel, **options)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self.result = self._call()
        except PairError as e:
            self.error = e.reason

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def end(self, timeout: float = 5.0):
        self._thread.join(timeout)
        assert not self.running, "the pairing goes on"
        return self.result


def by_digits(phone, talk) -> None:
    assert wait_until(lambda: talk.shown and phone.digits)
    phone.digits_ok.set()
    talk.confirmed.set()


def test_by_qr(phone):
    talk = Talk("qr", phone.port)
    time.sleep(0.2)
    assert talk.running  # it waits for the scan
    phone.scanned = SECRET
    paired = talk.end()
    assert (paired.f, paired.name) == (phone.fingerprint, "Fake phone")
    assert phone.tokens == {paired.token: "Desk PC"}


def test_by_digits(phone):
    talk = Talk("digits", phone.port)
    assert wait_until(lambda: talk.shown)
    assert talk.shown == [(phone.digits, "Fake phone")]
    phone.digits_ok.set()
    time.sleep(0.2)
    assert talk.running and not phone.tokens  # the phone's yes alone is not enough
    talk.confirmed.set()
    assert phone.tokens.get(talk.end().token) == "Desk PC"


def test_the_token_streams(phone):
    phone.scanned = SECRET
    paired = Talk("qr", phone.port).end()
    recorder = Recorder()
    client = PhoneClient("127.0.0.1", phone.port, recorder, token_for={paired.f: paired.token}.get)
    client.start()
    try:
        assert wait_until(lambda: client.state == "streaming")
    finally:
        client.stop()


@pytest.mark.parametrize("how", ["qr", "digits"])
def test_the_pc_may_start_before_the_phone(phone, how):
    phone.window.clear()
    phone.scanned = SECRET
    talk = Talk(how, phone.port)
    assert wait_until(lambda: len(phone.pair_starts) >= 3)
    assert talk.running and not talk.shown
    if how == "qr":
        assert len({s["np"] for s in phone.pair_starts}) == len(phone.pair_starts)  # a nonce is for one connection
    phone.window.set()
    if how == "digits":
        by_digits(phone, talk)
    assert talk.end()


def test_the_phone_may_come_to_the_network_later():
    phone = FakePhone(tls=True, port=0)
    phone.start()
    phone.stop()  # keeps its port number
    talk = Talk("qr", phone.port)
    time.sleep(0.2)
    phone.scanned = SECRET
    phone.window.set()
    phone.start()
    try:
        assert talk.end(15)
    finally:
        phone.stop()


def test_the_time_ends(phone):
    phone.window.clear()
    talk = Talk("qr", phone.port, window=0.5)
    assert talk.end() is None and talk.error == "timeout"
    phone.window.set()
    talk = Talk("qr", phone.port, window=0.5)
    assert talk.end() is None and talk.error == "timeout"
    assert wait_until(lambda: phone.pair_fails == ["timeout"])
    assert not phone.tokens


def test_a_wrong_secret(phone):
    phone.scanned = bytes(16)
    talk = Talk("qr", phone.port, window=0.6)
    assert talk.end() is None and talk.error == "timeout"
    assert len(phone.pair_starts) > 1 and not phone.tokens  # the phone lets others in, so it asked again


def test_another_pc_took_the_place(phone):
    """The phone says "busy" to a PC that waits for its scan when another one comes; this one asks again."""
    first = True

    def tamper(msg):
        nonlocal first
        if msg["step"] == "proof" and first:
            first = False
            return {"step": "fail", "reason": "busy"}
        return msg

    phone.tamper = tamper
    phone.scanned = SECRET
    talk = Talk("qr", phone.port)
    assert talk.end() and not first


@pytest.mark.parametrize("how", ["qr", "digits"])
def test_cancel_saves_nothing(phone, how):
    talk = Talk(how, phone.port)
    assert wait_until(lambda: phone.pair_starts and (how == "qr" or talk.shown))
    time.sleep(0.1)
    phone.digits_ok.set()
    talk.cancel.set()
    assert talk.end(1.0) is None and talk.error == "stopped"
    assert wait_until(lambda: phone.pair_fails == ["cancelled"])
    assert not phone.tokens


@pytest.mark.parametrize("how", ["qr", "digits"])
def test_the_phone_closes_its_window(phone, how):
    """Also while the user compares the numbers: a locked phone must show here at once."""
    talk = Talk(how, phone.port)
    assert wait_until(lambda: phone.pair_starts and (how == "qr" or talk.shown))
    time.sleep(0.1)
    phone.window.clear()
    assert talk.end(1.0) is None and talk.error == "cancelled"


def test_cancel_during_the_connect_and_the_handshake():
    with socket.create_server(("127.0.0.1", 0)) as silent:
        talk = Talk("qr", silent.getsockname()[1])
        time.sleep(0.3)
        talk.cancel.set()
        assert talk.end(1.0) is None and talk.error == "stopped"


def change(step: str, /, **new):
    return lambda msg: msg | new if msg["step"] == step else msg


def drop(step: str):
    return lambda msg: None if msg["step"] == step else msg


@pytest.mark.parametrize("how, tamper", [
    ("digits", change("nonce", nh="33" * 32)),  # not the one that the phone promised
    ("digits", change("commit", commit="")),
    ("digits", change("commit", commit="zz" * 32)),
    ("digits", change("nonce", nh=5)),
    ("qr", change("nonce", nh="33" * 31)),
    ("qr", change("proof", mac="33" * 32)),
    ("qr", change("proof", mac=None)),
    ("qr", change("proof", step="token", token="33" * 32)),  # a token before the proof
    ("digits", change("commit", step="token", token="33" * 32)),
    ("qr", change("token", token="33" * 31)),
])
def test_a_wrong_message_ends_it(phone, how, tamper):
    phone.scanned = SECRET
    phone.digits_ok.set()
    phone.tamper = tamper
    talk = Talk(how, phone.port)
    talk.confirmed.set()
    assert talk.end() is None and talk.error == "wrong"
    assert not talk.shown  # digits that an attacker could choose are never shown


def test_a_token_before_the_user_confirmed_here(phone):
    phone.digits_ok.set()
    original = phone.tamper

    def tamper(msg):
        if msg["step"] == "nonce":
            threading.Timer(0.2, lambda: phone._session._send(
                pair_client.encode_json(pair_client.MsgType.PAIR, {"step": "token", "token": "33" * 32}))).start()
        return original(msg)

    phone.tamper = tamper
    talk = Talk("digits", phone.port)
    assert talk.end() is None and talk.error == "wrong"


def test_lost_link_before_the_token_saves_nothing(phone):
    phone.scanned = SECRET
    phone.tamper = drop("token")
    talk = Talk("qr", phone.port)
    assert talk.end() is None and talk.error == "lost"
    assert not phone.tokens


def test_a_token_counts_only_with_auth_ok(phone):
    """The phone forgets a token when the connection ends before it is sure that it went out."""
    phone.scanned = SECRET
    phone.auth_ok_delay = 0.5
    talk = Talk("qr", phone.port)
    paired = talk.end()
    assert phone.tokens == {paired.token: "Desk PC"}


def test_lost_link_after_the_token_saves_nothing(phone):
    phone.scanned = SECRET
    phone.auth_ok_delay = 30
    talk = Talk("qr", phone.port)
    assert wait_until(lambda: phone.tokens)
    phone._session.close()
    assert talk.end() is None and talk.error == "lost"


class Relay:
    """A device in the middle with a certificate of its own: it reads and passes on everything."""

    def __init__(self, phone_port: int) -> None:
        self._phone_port = phone_port
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(OTHER_CERT)
        try:
            pc = context.wrap_socket(self._listener.accept()[0], server_side=True)
            phone, _ = secure.wrap(net.connect("127.0.0.1", self._phone_port, lambda: False))
            pc.setblocking(False)
            with pc, phone:
                while True:
                    for source, target in ((pc, phone), (phone, pc)):
                        try:
                            data = source.recv(65536)
                        except ssl.SSLWantReadError:
                            continue
                        if not data:
                            return
                        target.send(data)
                    select.select([pc, phone], [], [], 0.05)
        except OSError:
            pass

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def relay(phone):
    relay = Relay(phone.port)
    yield relay
    relay.close()


def test_man_in_the_middle_fails_by_qr(phone, relay):
    phone.scanned = SECRET
    talk = Talk("qr", relay.port, window=1.0)
    assert talk.end() is None and talk.error in ("wrong", "lost", "timeout")
    assert phone.pair_starts and not phone.tokens


def test_man_in_the_middle_shows_other_digits(phone, relay):
    talk = Talk("digits", relay.port)
    assert wait_until(lambda: talk.shown and phone.digits)
    assert talk.shown[0][0] != phone.digits  # one in a million times they agree by chance
    talk.cancel.set()
    talk.end()
    assert not phone.tokens


def test_token_found_after_an_address_change(phone, tmp_path):
    """The PC knows a phone by its certificate only."""
    from PySide6.QtCore import QSettings
    phones = PairedPhones(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    phone.scanned = SECRET
    paired = Talk("qr", phone.port).end()
    phones.save(paired.f, paired.name, paired.token)
    moved = FakePhone(tls=True, tokens=phone.tokens)  # the same certificate, another port
    moved.start()
    client = PhoneClient("127.0.0.1", moved.port, Recorder(), token_for=phones.get)
    client.start()
    try:
        assert wait_until(lambda: client.state == "streaming")
    finally:
        client.stop()
        moved.stop()


def test_nothing_secret_in_the_log(phone, caplog):
    caplog.set_level(logging.DEBUG)
    phone.scanned = SECRET
    paired = Talk("qr", phone.port).end()
    talk = Talk("digits", phone.port)
    by_digits(phone, talk)
    second = talk.end()
    text = caplog.text + repr(paired) + repr(second)
    for hidden in (SECRET.hex(), paired.token.hex(), second.token.hex(), phone.digits, repr(paired.token)):
        assert hidden not in text


def test_a_strange_pc_name(phone):
    phone.scanned = SECRET
    result = pair_qr("127.0.0.1", phone.port, SECRET, "\ud800" + "आ" * 300, threading.Event())
    assert phone.tokens[result.token] == "?" + "आ" * 59
    assert len(pair_client.encode_json(pair_client.MsgType.PAIR, phone.pair_starts[0])) < 1024


def test_the_digits_are_those_of_the_vectors():
    assert pairing.digits(b"\x11" * 32, b"\x22" * 32, b"\x33" * 32) == "375264"
