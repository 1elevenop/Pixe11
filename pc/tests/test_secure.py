"""The PC's side of TLS: PhoneClient against a 0.6 phone, a 0.5 phone, and phones that misbehave."""
import json
import logging
import select
import socket
import ssl
import struct
import threading
import time
from pathlib import Path

import pytest

from phonecam import net, secure
from phonecam.net import PhoneClient
from phonecam.protocol import MsgType, encode_json
from tools.fake_phone import FakePhone

from tests.test_net import Recorder, wait_until

TOKEN = bytes(range(100, 132))
OTHER_CERT = Path(__file__).parent / "data" / "test-phone-2.pem"
CLIENT_THREAD = "phonecam-client"
BIG_FRAME = bytes(range(256)) * 570  # 146 KB: 35 Mbit/s at 30 fps, about 9 TLS records


@pytest.fixture
def phone():
    """A 0.6 phone that knows TOKEN."""
    phone = FakePhone(tls=True, tokens={TOKEN: "PC"})
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()


@pytest.fixture
def make_client():
    clients = []

    def make(phone, listener, **options) -> PhoneClient:
        options.setdefault("token_for", {phone.fingerprint: TOKEN}.get if isinstance(phone, FakePhone) else lambda f: None)
        clients.append(PhoneClient("127.0.0.1", phone.port, listener, **options))
        return clients[-1]

    yield make
    for client in clients:
        client.stop()


class Server:
    """Accepts connections one by one and gives each to `handle(conn, number)`; closes it after that."""

    def __init__(self, handle) -> None:
        self._handle = handle
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.count = 0
        self.closing = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self.count += 1
            with conn:
                try:
                    self._handle(conn, self.count)
                except OSError:
                    pass

    def close(self) -> None:
        self.closing.set()
        self._listener.close()
        self._thread.join(2)


@pytest.fixture
def serve():
    servers = []

    def make(handle) -> Server:
        servers.append(Server(handle))
        return servers[-1]

    yield make
    for server in servers:
        server.close()


def records(raw: bytes) -> list[tuple[int, bytes]]:
    """Splits what a TLS client sent into (type, body); the last record may be cut off. Fails on anything else."""
    out, pos = [], 0
    while pos + 5 <= len(raw):
        kind, major, minor, size = struct.unpack_from(">BBBH", raw, pos)
        assert kind in (0x14, 0x15, 0x16, 0x17) and major == 3 and minor <= 3 and size <= 16384 + 256, (
            f"not a TLS record at byte {pos}: {bytes(raw[pos:pos + 16])!r}")
        out.append((kind, bytes(raw[pos + 5:pos + 5 + size])))
        pos += 5 + size
    return out


def client_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == CLIENT_THREAD]


# -- a 0.6 phone ----------------------------------------------------------


def test_stream_over_tls(phone, make_client, caplog):
    caplog.set_level(logging.DEBUG)
    rec = Recorder()
    client = make_client(phone, rec, code="4321")
    client.start()
    assert rec.video10.wait(5) and rec.audio
    assert rec.hello and rec.config["width"] == 1280
    assert rec.states == ["connecting", "streaming"]
    assert client.send_control({"cmd": "torch", "on": True}) is True
    assert wait_until(lambda: {"cmd": "torch", "on": True} in phone.controls)
    client.stop()
    assert phone.auths == [{"token": TOKEN.hex(), "client": "phonecam-pc", "version": 2}]
    assert phone.connections == 1
    lines = [r.getMessage() for r in caplog.records]
    assert sum("TLSv1.3" in line for line in lines) == 1  # version and cipher, once for the connection
    assert not any(TOKEN.hex() in line or "4321" in line or repr(TOKEN) in line for line in lines)


def test_wrap_gives_the_hash_of_the_certificate(phone):
    tls, f = secure.wrap(socket.create_connection(("127.0.0.1", phone.port)))
    with tls:
        assert f == phone.fingerprint and len(f) == 32
        assert tls.version() == "TLSv1.3"


def test_stream_over_tls_1_2(phone, make_client):
    phone.newest_tls = ssl.TLSVersion.TLSv1_2
    phone.frame = BIG_FRAME
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert rec.video10.wait(5) and all(p.data == BIG_FRAME for p in rec.video)
    assert client.send_control({"cmd": "torch", "on": True}) is True
    assert wait_until(lambda: {"cmd": "torch", "on": True} in phone.controls)


def test_only_modern_ciphers_are_offered():
    names = [c["name"] for c in secure._context().get_ciphers()]
    assert names and all(n.startswith("TLS_") or (n.startswith("ECDHE-") and ("GCM" in n or "CHACHA20" in n))
                         for n in names), names


def test_frames_larger_than_a_tls_record(phone, make_client):
    phone.frame = BIG_FRAME
    rec = Recorder()
    make_client(phone, rec).start()
    assert rec.video10.wait(5)
    assert all(p.data == BIG_FRAME for p in rec.video)


def test_token_is_never_sent_to_an_unknown_certificate(make_client):
    phone = FakePhone(tls=True, tokens={TOKEN: "PC"}, cert=OTHER_CERT)  # a fake phone with a certificate of its own
    phone.start()
    try:
        rec = Recorder()
        real = FakePhone()
        assert real.fingerprint != phone.fingerprint
        client = make_client(phone, rec, token_for={real.fingerprint: TOKEN}.get, code="4321", allow_old=True)
        client.start()
        assert wait_until(lambda: client.state == "not_paired")
        assert wait_until(lambda: not client_threads())
        time.sleep(0.2)
        assert phone.connections == 1 and phone.auths == []
        wire = phone.wires[0]
        assert wire.plain == b""  # nothing at all after the handshake
        assert TOKEN not in wire.raw and TOKEN.hex().encode() not in wire.raw and b"4321" not in wire.raw
        assert rec.states == ["connecting", "not_paired"]
    finally:
        phone.stop()


def test_not_paired_stops_without_retry(phone, make_client):
    phone.tokens.clear()  # the user removed this PC on the phone
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "not_paired")
    time.sleep(2.5)
    assert phone.connections == 1 and len(phone.auths) == 1
    assert rec.states == ["connecting", "not_paired"]
    assert not client_threads()


def test_a_certificate_that_changes_between_two_connections(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone.stop()
    phone.cert = OTHER_CERT
    phone.start()
    assert wait_until(lambda: client.state == "not_paired")
    assert len(phone.auths) == 1  # only the first connection got the token
    assert phone.wires[-1].plain == b""


def test_reconnect_after_a_dropped_link(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone._session.close()
    assert wait_until(lambda: rec.states.count("streaming") == 2)
    assert rec.states == ["connecting", "streaming", "reconnecting", "streaming"]
    assert [a["token"] for a in phone.auths] == [TOKEN.hex()] * 2


def test_queued_commands_do_not_survive_a_reconnect(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone.deaf.set()
    pad = "x" * 60_000  # fills the network buffers, so the rest waits in the queue
    sent = 0
    while client.send_control({"cmd": "old", "n": sent, "pad": pad}):
        sent += 1
    assert sent > net.QUEUE_MAX
    before = len(phone.controls)
    phone._session.close()
    assert wait_until(lambda: client.state == "reconnecting")
    assert client.send_control({"cmd": "old"}) is False
    phone.deaf.clear()
    assert wait_until(lambda: client.state == "streaming")
    assert client.send_control({"cmd": "new"}) is True
    assert wait_until(lambda: {"cmd": "new"} in phone.controls)
    assert phone.controls[before:] == [{"cmd": "new"}]


# -- an old phone, and what only looks like one -----------------------------


def close_on_hello(conn, _number) -> None:
    """What Pixe11 0.5 does on a TLS hello: it reads 5 bytes, does not know the type, and closes (a reset, since
    the rest of the hello was not read)."""
    conn.settimeout(5)
    conn.recv(5)


def test_old_phone_gives_update_needed(fake_phone, make_client):
    rec = Recorder()
    client = make_client(fake_phone, rec, code="1234")  # allow_old is off
    client.start()
    assert wait_until(lambda: client.state == "update_needed")
    time.sleep(1.5)
    assert rec.states == ["connecting", "update_needed"]
    assert fake_phone.auths == [] and all(b"1234" not in w.raw for w in fake_phone.wires)
    assert fake_phone.connections == 2 and not client_threads()


def test_old_phone_that_resets_the_connection(serve, make_client):
    client = make_client(serve(close_on_hello), Recorder())
    client.start()
    assert wait_until(lambda: client.state == "update_needed")


def test_a_peer_that_does_not_answer_in_tls_is_old(serve, make_client):
    def handle(conn, _number):
        conn.settimeout(5)
        conn.recv(65536)
        conn.sendall(encode_json(MsgType.AUTH_FAIL, {"reason": "bad_code"}))
        conn.recv(65536)

    client = make_client(serve(handle), Recorder())
    client.start()
    assert wait_until(lambda: client.state == "update_needed")


def test_old_phone_streams_when_allowed_and_reconnects_straight(fake_phone, make_client):
    rec = Recorder()
    client = make_client(fake_phone, rec, code="1234", allow_old=True)
    client.start()
    assert rec.video10.wait(5)
    assert rec.states == ["connecting", "streaming"]
    assert fake_phone.auths == [{"code": "1234", "client": "phonecam-pc", "version": 1}]
    connections = fake_phone.connections
    fake_phone._session.close()
    assert wait_until(lambda: rec.states.count("streaming") == 2)
    assert fake_phone.connections == connections + 1  # no TLS hello in between


def test_paired_phone_is_never_reached_without_tls(fake_phone, make_client):
    rec = Recorder()
    client = make_client(fake_phone, rec, code="1234", allow_old=True, paired=True)
    client.start()
    assert wait_until(lambda: client.state == "update_needed")
    time.sleep(0.5)
    assert fake_phone.auths == []
    assert all(records(w.raw)[0][0] == 0x16 for w in fake_phone.wires)


def test_no_old_protocol_once_tls_has_worked(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec, code="1234", allow_old=True)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone.stop()
    phone.tls = False  # something else answers at this address now, in the old protocol
    phone.start()
    connections = phone.connections
    assert wait_until(lambda: phone.connections >= connections + 2, timeout=8)
    time.sleep(0.5)  # time enough for a try in the old protocol
    assert len(phone.auths) == 1 and "token" in phone.auths[0]
    assert client.state == "reconnecting"  # a phone that spoke TLS a moment ago is not an old phone
    phone.stop()
    phone.tls = True
    phone.start()
    assert wait_until(lambda: client.state == "streaming", timeout=10)


@pytest.mark.parametrize("allow_old", [False, True])
def test_one_closed_connection_is_not_an_old_phone(phone, make_client, serve, allow_old):
    """A Wi-Fi hiccup during the first hello, then the phone answers: TLS, and never the code."""
    seen = []

    def handle(conn, number):
        if number == 1:
            return close_on_hello(conn, number)
        with socket.create_connection(("127.0.0.1", phone.port)) as up:
            while True:
                for sock in select.select([conn, up], [], [], 5)[0]:
                    data = sock.recv(65536)
                    if not data:
                        return
                    if sock is conn:
                        seen.append(data)
                    (up if sock is conn else conn).sendall(data)

    rec = Recorder()
    client = make_client(serve(handle), rec, token_for={phone.fingerprint: TOKEN}.get, code="4321", allow_old=allow_old)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    assert rec.states == ["connecting", "streaming"]
    client.stop()
    assert seen[0][0] == 0x16 and b"4321" not in b"".join(seen)


@pytest.mark.parametrize("allow_old", [False, True])
def test_a_peer_that_closes_before_the_hello_is_not_an_old_phone(serve, make_client, allow_old):
    """A full connection limit, or adb's forward while Pixe11 is not started on the phone: accepted, then closed."""
    server = serve(lambda conn, number: None)
    rec = Recorder()
    client = make_client(server, rec, code="1234", allow_old=allow_old)
    client.start()
    assert wait_until(lambda: server.count >= 4, timeout=8)
    assert set(rec.states) == {"connecting", "reconnecting"}


def test_a_refused_connection_is_not_an_old_phone(make_client):
    phone = FakePhone()
    phone.start()
    phone.stop()
    rec = Recorder()
    client = make_client(phone, rec, code="1234", allow_old=True)
    client.start()
    time.sleep(3)
    assert rec.states == ["connecting", "reconnecting"]


def test_a_phone_that_refuses_the_old_protocol(phone):
    with socket.create_connection(("127.0.0.1", phone.port), timeout=5) as conn:
        conn.sendall(encode_json(MsgType.AUTH, {"code": "1234", "client": "phonecam-pc", "version": 1}))
        assert conn.recv(4096) == encode_json(MsgType.AUTH_FAIL, {"reason": "update_needed"})


@pytest.mark.parametrize("reason", ["not_paired", "update_needed"])
def test_the_phones_refusal_becomes_the_state(serve, make_client, reason):
    def handle(conn, _number):
        conn.settimeout(5)
        if conn.recv(1, socket.MSG_PEEK) != b"\x02":
            return close_on_hello(conn, 0)
        conn.recv(4096)
        conn.sendall(encode_json(MsgType.AUTH_FAIL, {"reason": reason}))

    rec = Recorder()
    fails = []
    rec.on_auth_fail = lambda *a, **k: fails.append((a, k))
    client = make_client(serve(handle), rec, code="1234", allow_old=True)
    client.start()
    assert wait_until(lambda: client.state == reason)
    assert rec.states == ["connecting", reason]
    assert fails == [((reason, None), {"retrying": False})]


def test_a_phone_updated_during_the_stream_is_reached_over_tls(fake_phone, make_client):
    rec = Recorder()
    client = make_client(fake_phone, rec, code="1234", allow_old=True)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    fake_phone.stop()
    fake_phone.tls, fake_phone.tokens = True, {TOKEN: "PC"}
    fake_phone.start()
    assert wait_until(lambda: rec.states.count("streaming") == 2, timeout=8)
    assert "update_needed" not in rec.states and "token" in fake_phone.auths[-1]


# -- time limits and stop() -------------------------------------------------


def test_handshake_with_a_silent_server_ends_after_the_connect_timeout(serve, make_client):
    server = serve(lambda conn, number: server.closing.wait(20))
    rec = Recorder()
    client = make_client(server, rec, code="1234", allow_old=True)
    t0 = time.monotonic()
    client.start()
    assert wait_until(lambda: client.state == "reconnecting", timeout=net.CONNECT_TIMEOUT + 2)
    assert net.CONNECT_TIMEOUT - 0.2 < time.monotonic() - t0 < net.CONNECT_TIMEOUT + 1
    assert rec.states == ["connecting", "reconnecting"]


def test_stop_during_the_handshake_returns_within_1s(serve, make_client):
    server = serve(lambda conn, number: server.closing.wait(20))
    rec = Recorder()
    client = make_client(server, rec)
    client.start()
    assert wait_until(lambda: server.count == 1)
    time.sleep(0.3)
    t0 = time.monotonic()
    client.stop()
    assert time.monotonic() - t0 < 1.0
    assert rec.states == ["connecting", "stopped"] and not client_threads()


def test_quiet_link_ends_after_the_idle_timeout(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert rec.video10.wait(5)
    phone.silent.set()
    t0 = time.monotonic()
    assert wait_until(lambda: client.state == "reconnecting", timeout=net.IDLE_TIMEOUT + 2)
    assert net.IDLE_TIMEOUT - 0.3 < time.monotonic() - t0 < net.IDLE_TIMEOUT + 1


def test_a_quiet_link_does_not_spin(phone, make_client, monkeypatch):
    monkeypatch.setattr(net, "IDLE_TIMEOUT", 30.0)
    client = make_client(phone, Recorder())
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone.silent.set()
    time.sleep(0.3)
    calls = []
    real = select.select

    def counting(*args):
        if threading.current_thread().name == CLIENT_THREAD:
            calls.append(args)
        return real(*args)

    monkeypatch.setattr(net.select, "select", counting)
    client.send_control({"cmd": "keyframe"})  # one wake-up
    time.sleep(1.5)
    assert 1 <= len(calls) <= 3
    t0 = time.monotonic()
    client.stop()  # and it wakes at once from a wait of 30 s
    assert time.monotonic() - t0 < 0.5


def test_commands_under_load(phone, make_client):
    phone.frame = BIG_FRAME
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    n = lost = 0
    start = time.monotonic()
    while (due := start + n * 0.005) < start + 30:
        time.sleep(max(0.0, due - time.monotonic()))
        lost += not client.send_control({"cmd": "zoom", "n": n})
        n += 1
    assert lost == 0
    assert wait_until(lambda: len(phone.controls) >= n)
    assert [c["n"] for c in phone.controls] == list(range(n))
    assert rec.states == ["connecting", "streaming"]
    assert len(rec.video) > 600 and all(p.data == BIG_FRAME for p in rec.video)


def test_peer_that_stops_reading_does_not_block_the_window(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    phone.deaf.set()
    pad = "x" * 60_000
    slowest, results = 0.0, []
    for i in range(3000):
        t0 = time.monotonic()
        results.append(client.send_control({"cmd": "zoom", "n": i, "pad": pad}))
        slowest = max(slowest, time.monotonic() - t0)
        if results[-20:] == [False] * 20:
            break
    assert results[-20:] == [False] * 20  # full: dropped, and the caller knows
    assert slowest < 0.2
    video = len(rec.video)
    assert wait_until(lambda: len(rec.video) > video + 10)  # the picture goes on
    phone.deaf.clear()
    assert wait_until(lambda: client.send_control({"cmd": "after"}))
    assert wait_until(lambda: {"cmd": "after"} in phone.controls)
    ours = [c["n"] for c in phone.controls if "n" in c]
    assert ours == [i for i, ok in enumerate(results) if ok]  # in order, nothing lost that was accepted
    phone.deaf.set()
    while client.send_control({"cmd": "zoom", "pad": pad}):
        pass
    t0 = time.monotonic()
    client.stop()
    assert time.monotonic() - t0 < 1.0


def test_no_plain_bytes_after_the_handshake(phone, make_client):
    phone.frame = BIG_FRAME
    for round_ in range(20):
        client = make_client(phone, Recorder())
        client.start()
        assert wait_until(lambda: client.state == "streaming")
        going = threading.Event()

        def spam():
            while client.state == "streaming":
                client.send_control({"cmd": "PLAINTEXT-MARKER"})
                going.set()

        sender = threading.Thread(target=spam)
        sender.start()
        assert going.wait(2)
        time.sleep(0.001 * round_)
        client.stop()
        sender.join(2)
        time.sleep(0.05)
        raw = bytes(phone.wires[-1].raw)
        assert b"PLAINTEXT" not in raw
        kinds = [kind for kind, _ in records(raw)]
        assert kinds[0] == 0x16 and 0x17 in kinds
        assert set(kinds[kinds.index(0x17):]) == {0x17}  # from the first encrypted record on, nothing else


def test_stop_from_a_listener_callback(phone, make_client):
    rec = Recorder()
    client = make_client(phone, rec)
    took = []

    def on_video(pkt):
        t0 = time.monotonic()
        client.stop()
        took.append(time.monotonic() - t0)

    rec.on_video = on_video
    client.start()
    assert wait_until(lambda: took)
    assert took[0] < 0.5
    assert wait_until(lambda: not client_threads())
    assert len(took) == 1 and rec.states == ["connecting", "streaming", "stopped"]


def test_start_right_after_stop_in_a_callback(phone, make_client):
    """The thread of the first round is still in the callback when the second one starts: it must not live on."""
    rec = Recorder()
    client = make_client(phone, rec)
    restarted = threading.Event()

    def on_hello(_msg):
        if not restarted.is_set():
            restarted.set()
            client.stop()
            client.start()

    rec.on_hello = on_hello
    client.start()
    assert restarted.wait(5)
    assert wait_until(lambda: rec.states.count("streaming") == 2)
    assert wait_until(lambda: len(client_threads()) == 1)
    time.sleep(0.3)
    assert client.state == "streaming" and phone.connections == 2


def test_two_quick_rounds_leave_nothing_behind(phone, make_client):
    client = make_client(phone, Recorder())
    for _ in range(2):
        client.start()
        client.stop()
    assert not client_threads()
    client.start()
    assert wait_until(lambda: client.state == "streaming")
    client.stop()
    assert not client_threads() and client.send_control({"cmd": "keyframe"}) is False


def test_sockets_are_closed(phone, make_client, recwarn):
    """Every round's sockets, the wake-up pair included, are closed and not left to the garbage collector."""
    made = []
    real = socket.socketpair
    net.socket.socketpair = lambda *a: made.append(real(*a)) or made[-1]
    try:
        client = make_client(phone, Recorder())
        for _ in range(3):
            client.start()
            assert wait_until(lambda: client.state == "streaming")
            client.stop()
    finally:
        net.socket.socketpair = real
    assert len(made) == 3 and all(s.fileno() == -1 for pair in made for s in pair)
    assert not [w for w in recwarn if issubclass(w.category, ResourceWarning)]
