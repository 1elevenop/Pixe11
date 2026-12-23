"""Fake PhoneCam phone: speaks the wire protocol so the PC side can be tested without a device.

Run standalone:   uv run python tools/fake_phone.py --port 4747
Probe a server:   uv run python tools/fake_phone.py --probe 127.0.0.1:4747
"""

import argparse
import hashlib
import json
import os
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

if __package__ in (None, ""):  # run as a script: make `phonecam` importable
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av  # noqa: E402

from phonecam import pairing  # noqa: E402
from phonecam.protocol import (  # noqa: E402
    FrameReader,
    MsgType,
    ProtocolError,
    encode,
    encode_json,
    pack_audio,
    pack_video,
)

AUDIO_CHUNK = bytes(960)  # 10 ms of s16le mono 48 kHz silence
AUDIO_PERIOD = 0.010
STATUS_PERIOD = 1.0
AUTH_TIMEOUT = 5.0
TEST_CERT = Path(__file__).resolve().parent.parent / "tests" / "data" / "test-phone.pem"
_TLS_HANDSHAKE = b"\x16"  # the first byte of a TLS connection; the old protocol starts with AUTH (2)


class Wire:
    """What one connection sent to the phone: every byte as it came (`raw`), and what was inside TLS (`plain`)."""

    def __init__(self) -> None:
        self.raw = bytearray()
        self.plain = bytearray()


class _PlainConn:
    """A TCP connection that keeps what it receives."""

    def __init__(self, conn: socket.socket, wire: Wire) -> None:
        self._conn = conn
        self._wire = wire

    def recv(self, size: int) -> bytes:
        data = self._conn.recv(size)
        self._wire.raw += data
        return data

    def sendall(self, data: bytes) -> None:
        self._conn.sendall(data)


class _TlsConn(_PlainConn):
    """The phone's side of TLS for a reader and a sender thread. An SSLSocket must not be used by two threads, so
    this is an SSLObject behind a lock, which nobody holds while waiting for the network."""

    def __init__(self, conn: socket.socket, wire: Wire, cert: Path,
                 newest: ssl.TLSVersion) -> None:
        super().__init__(conn, wire)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.maximum_version = newest
        context.load_cert_chain(cert)
        self._in, self._out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self._ssl = context.wrap_bio(self._in, self._out, server_side=True)
        self._ssl_lock = threading.Lock()
        self._send_lock = threading.Lock()  # taken before _ssl_lock: records go out in the order they were made
        try:
            while True:
                try:
                    self._ssl.do_handshake()
                    break
                except ssl.SSLWantReadError:
                    self._conn.sendall(self._out.read())
                    self._receive()
        finally:
            self._conn.sendall(self._out.read())  # the last flight, or the alert that says what was wrong

    def _receive(self) -> None:
        data = super().recv(65536)
        if not data:
            raise ConnectionError("peer closed")
        with self._ssl_lock:
            self._in.write(data)

    def recv(self, size: int) -> bytes:
        while True:
            with self._ssl_lock:
                try:
                    data = self._ssl.read(size)
                    self._wire.plain += data
                    return data
                except ssl.SSLWantReadError:
                    pass
            self._receive()

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        with self._send_lock:
            while view:
                with self._ssl_lock:
                    view = view[self._ssl.write(view):]  # one TLS record at a time
                    records = self._out.read()
                self._conn.sendall(records)


class _Encoder:
    """testsrc2 frames -> libx264 Annex-B packets (SPS/PPS repeated on every keyframe)."""

    def __init__(self, width: int, height: int, fps: int, bitrate_kbps: int) -> None:
        self._graph = av.filter.Graph()
        src = self._graph.add("testsrc2", f"size={width}x{height}:rate={fps}")
        sink = self._graph.add("buffersink")
        src.link_to(sink)
        self._graph.configure()
        self._sink = sink
        ctx = av.CodecContext.create("libx264", "w")
        ctx.width, ctx.height = width, height
        ctx.pix_fmt = "yuv420p"
        ctx.time_base = Fraction(1, fps)
        ctx.framerate = fps
        ctx.gop_size = fps * 2
        ctx.bit_rate = bitrate_kbps * 1000
        # annexb=1 + repeat-headers=1: start codes, and SPS/PPS in front of every IDR.
        ctx.options = {
            "tune": "zerolatency",
            "preset": "ultrafast",
            "x264-params": "annexb=1:repeat-headers=1:scenecut=0",
        }
        self._ctx = ctx
        self._index = 0

    def next_packet(self, force_keyframe: bool) -> tuple[bool, bytes]:
        frame = self._sink.pull().reformat(format="yuv420p")
        # The filter marks every frame as I; reset it so only requested/GOP frames are keyframes.
        picture_type = av.video.frame.PictureType
        frame.pict_type = picture_type.I if force_keyframe else picture_type.NONE
        frame.pts = self._index
        frame.time_base = self._ctx.time_base
        self._index += 1
        packets = self._ctx.encode(frame)  # zerolatency: one packet per frame
        keyframe = any(p.is_keyframe for p in packets)
        return keyframe, b"".join(bytes(p) for p in packets)


class _Session:
    """One connected client: auth, then paced VIDEO/AUDIO/STATUS while a reader thread takes CONTROLs."""

    def __init__(self, phone: "FakePhone", conn: socket.socket) -> None:
        self._phone = phone
        self._conn = conn
        self.wire = Wire()
        self._io = _PlainConn(conn, self.wire)
        self._secure = False
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()  # guards the two fields below, written by the reader thread
        self._force_keyframe = True  # keyframe immediately for a new client
        self._pending_stream: dict | None = None
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, name="fakephone-session", daemon=True)
        self.reader_thread: threading.Thread | None = None

    def close(self) -> None:
        self.closed.set()
        try:
            self._conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._conn.close()
        except OSError:
            pass

    def _send(self, data: bytes) -> None:
        with self._send_lock:
            self._io.sendall(data)

    def _recv_messages(self, reader: FrameReader) -> list[tuple[MsgType, bytes]]:
        data = self._io.recv(65536)
        if not data:
            raise ConnectionError("peer closed")
        return reader.feed(data)

    def _authenticate(self) -> bool:
        reader = FrameReader()
        self._conn.settimeout(AUTH_TIMEOUT)
        if self._phone.tls and self._conn.recv(1, socket.MSG_PEEK) == _TLS_HANDSHAKE:
            self._io = _TlsConn(self._conn, self.wire, self._phone.cert, self._phone.newest_tls)
            self._secure = True
        while True:
            for msg_type, payload in self._recv_messages(reader):
                if msg_type == MsgType.PAIR and self._secure:
                    return self._pair(json.loads(payload), reader)
                if msg_type != MsgType.AUTH:
                    continue
                try:
                    msg = json.loads(payload)
                except ValueError:
                    msg = None
                msg = msg if isinstance(msg, dict) else {}
                self._phone.auths.append(msg)
                refused = self._refusal(msg)
                if refused is None:
                    self._send(encode(MsgType.AUTH_OK, b""))
                    return True
                self._send(encode_json(MsgType.AUTH_FAIL, refused))
                return False

    def _pair(self, start: dict, reader: FrameReader) -> bool:
        """The phone's side of pairing, as PairingSession.kt. True: paired, and AUTH_OK is sent."""
        phone = self._phone
        phone.pair_starts.append(start)
        self._conn.settimeout(None)
        inbox: list[dict] = []
        gone = threading.Event()

        def read() -> None:  # so that a wait for the user also sees the PC leave
            try:
                while not gone.is_set():
                    for msg_type, payload in self._recv_messages(reader):
                        if msg_type != MsgType.PAIR:
                            gone.set()
                            return
                        inbox.append(json.loads(payload))
            except (OSError, ProtocolError, ValueError):
                gone.set()

        def say(**msg) -> None:
            msg = phone.tamper(msg)
            if msg is None:  # the link breaks here
                self.close()
                raise ConnectionError("dropped by the test")
            self._send(encode_json(MsgType.PAIR, msg))

        def wait(ready) -> None:
            while not ready():
                if any(m.get("step") == "fail" for m in inbox):
                    phone.pair_fails.append(inbox[-1]["reason"])
                    raise ConnectionError("the PC gave up")
                if gone.is_set() or self.closed.is_set():
                    raise ConnectionError("the PC is gone")
                if not phone.window.is_set():
                    say(step="fail", reason="cancelled")
                    raise ConnectionError("the window was closed")
                time.sleep(0.005)

        def expect(step: str) -> dict:
            wait(lambda: any(m.get("step") != "fail" for m in inbox))
            msg = inbox.pop(0)
            if msg.get("step") != step:
                raise ConnectionError(f"{msg.get('step')} instead of {step}")
            return msg

        if not phone.window.is_set():
            self._send(encode_json(MsgType.PAIR, {"step": "fail", "reason": "closed"}))
            return False
        threading.Thread(target=read, name="fakephone-pair", daemon=True).start()
        f, nh = phone.fingerprint, os.urandom(32)
        if start["how"] == "qr":
            np = bytes.fromhex(start["np"])
            say(step="nonce", nh=nh.hex(), name=phone.name)
            mac = bytes.fromhex(expect("proof")["mac"])
            wait(lambda: phone.scanned is not None)
            if mac != pairing.proof(phone.scanned, "pc", f, np, nh):
                say(step="fail", reason="busy")  # as the phone: another PC may have that code
                return False
            say(step="proof", mac=pairing.proof(phone.scanned, "phone", f, np, nh).hex())
            expect("ok")
        else:
            say(step="commit", commit=pairing.commit(nh).hex())
            np = bytes.fromhex(expect("nonce")["np"])
            phone.digits = pairing.digits(f, np, nh)
            say(step="nonce", nh=nh.hex(), name=phone.name)
            expect("ok")
            wait(phone.digits_ok.is_set)
        token = os.urandom(32)
        say(step="token", token=token.hex())
        phone.tokens[token] = start["name"]
        if gone.wait(phone.auth_ok_delay):  # the PC left before it was sure: the real phone forgets it
            del phone.tokens[token]
            return False
        self._send(encode(MsgType.AUTH_OK, b""))
        gone.wait(5)  # our PC app connects again; the reader above has this connection
        return False

    def _refusal(self, msg: dict) -> dict | None:
        """The AUTH_FAIL payload for this AUTH, or None when it is right."""
        if self._secure:
            try:
                token = bytes.fromhex(msg.get("token", ""))
            except (TypeError, ValueError):
                token = b""
            return None if token in self._phone.tokens else {"reason": "not_paired"}
        if self._phone.tls and not self._phone.allow_old:
            return {"reason": "update_needed"}
        return None if msg.get("code") == self._phone.code else self._phone.auth_fail

    def _read_controls(self) -> None:
        reader = FrameReader()
        try:
            self._conn.settimeout(None)
            while not self.closed.is_set():
                if self._phone.deaf.is_set():
                    self.closed.wait(0.02)
                    continue
                for msg_type, payload in self._recv_messages(reader):
                    if msg_type != MsgType.CONTROL:
                        continue
                    msg = json.loads(payload)
                    self._phone.controls.append(msg)
                    with self._lock:
                        if msg.get("cmd") == "keyframe":
                            self._force_keyframe = True
                        elif msg.get("cmd") == "stream":
                            self._pending_stream = msg
        except (OSError, ConnectionError, ProtocolError, ValueError):
            pass
        finally:
            self.closed.set()

    @staticmethod
    def _config_message(width: int, height: int, fps: int, bitrate_kbps: int) -> bytes:
        return encode_json(
            MsgType.CONFIG,
            {"codec": "h264", "width": width, "height": height, "fps": fps, "bitrate_kbps": bitrate_kbps},
        )

    def _run(self) -> None:
        try:
            if not self._authenticate():
                return
            hello, self._phone.first_hello = self._phone.first_hello, None
            if hello is None:
                self._send(encode_json(MsgType.HELLO, {"cameras": [{"id": "0", "facing": "back"}]}))
            else:
                self._send(encode(MsgType.HELLO, hello))
            width, height, fps = self._phone.width, self._phone.height, self._phone.fps
            bitrate = 4000
            encoder = _Encoder(width, height, fps, bitrate)
            self._send(self._config_message(width, height, fps, bitrate))
            self.reader_thread = threading.Thread(target=self._read_controls, name="fakephone-reader", daemon=True)
            self.reader_thread.start()
            self._stream_loop(encoder, width, height, fps, bitrate)
        except (OSError, ConnectionError, ProtocolError):
            pass
        finally:
            self.close()

    def _stream_loop(self, encoder: _Encoder, width: int, height: int, fps: int, bitrate: int) -> None:
        start = time.monotonic()
        next_video = next_audio = start
        next_status = start + STATUS_PERIOD
        window_start, window_frames = start, 0
        fps_measured = float(fps)
        while not self.closed.is_set():
            if self._phone.silent.is_set():
                self.closed.wait(0.02)
                continue
            now = time.monotonic()
            pts_us = int((now - start) * 1_000_000)
            if now >= next_audio:
                self._send(encode(MsgType.AUDIO, pack_audio(pts_us, AUDIO_CHUNK)))
                next_audio += AUDIO_PERIOD
            if now >= next_video:
                with self._lock:
                    force = self._force_keyframe
                    self._force_keyframe = False
                    new_stream, self._pending_stream = self._pending_stream, None
                if new_stream is not None:
                    width = int(new_stream.get("width", width))
                    height = int(new_stream.get("height", height))
                    fps = int(new_stream.get("fps", fps))
                    bitrate = int(new_stream.get("bitrate_kbps", bitrate))
                    encoder = _Encoder(width, height, fps, bitrate)
                    self._send(self._config_message(width, height, fps, bitrate))
                    force = True
                if self._phone.frame is None:
                    keyframe, data = encoder.next_packet(force)
                else:
                    keyframe, data = True, self._phone.frame
                self._send(encode(MsgType.VIDEO, pack_video(keyframe, pts_us, data)))
                window_frames += 1
                next_video += 1.0 / fps
                if next_video < now - 1.0:  # fell far behind (slow encode): resync instead of bursting
                    next_video = now
            if now >= next_status:
                elapsed = now - window_start
                if elapsed > 0:
                    fps_measured = round(window_frames / elapsed, 1)
                window_start, window_frames = now, 0
                status = {"battery": 80, "charging": True, "temp_c": 30.0, "fps": fps_measured, "bitrate_kbps": bitrate}
                if self._phone.rotation is not None:
                    status["rotation"] = self._phone.rotation
                self._send(encode_json(MsgType.STATUS, status))
                next_status += STATUS_PERIOD
            wait = min(next_video, next_audio, next_status) - time.monotonic()
            if wait > 0:
                self.closed.wait(wait)


class FakePhone:
    """By default a phone with Pixe11 0.5: the old protocol with `code`, and it closes on a TLS hello.

    `tls=True` is a 0.6 phone: TLS with the certificate and key in `cert`, and AUTH with one of `tokens` (token
    bytes -> the PC's name). It refuses the old protocol with "update_needed" unless `allow_old`."""

    def __init__(
        self,
        code: str = "1234",
        width: int = 1280,
        height: int = 720,
        fps: int = 30,
        port: int = 0,
        host: str = "127.0.0.1",
        *,
        tls: bool = False,
        tokens: dict[bytes, str] | None = None,
        allow_old: bool = False,
        cert: Path = TEST_CERT,
    ) -> None:
        self.tls = tls
        self.tokens = dict(tokens or {})
        self.allow_old = allow_old
        self.cert = cert
        self.newest_tls = ssl.TLSVersion.MAXIMUM_SUPPORTED  # Android 9 has only 1.2
        self.code = code
        self.width = width
        self.height = height
        self.fps = fps
        self.port = port
        self.host = host
        self.controls: list[dict] = []
        self.connections = 0  # TCP connections
        self.auths: list[dict] = []  # every AUTH that came
        self.wires: list[Wire] = []  # what each connection sent, oldest first
        self.silent = threading.Event()  # set: the stream pauses, the connection stays
        self.deaf = threading.Event()  # set: nothing is read from the connection
        self.frame: bytes | None = None  # send these bytes as every video frame instead of encoding a picture
        self.auth_fail: dict = {"reason": "bad_code"}  # AUTH_FAIL payload for a wrong code
        self.rotation: int | None = None  # STATUS "rotation" (None: omitted, like an old phone)
        self.first_hello: bytes | None = None  # raw HELLO payload for the next session only
        # Pairing: `window` is "Pair a PC" open on the phone; `scanned` and `digits_ok` are what its user does.
        self.name = "Fake phone"
        self.window = threading.Event()
        self.scanned: bytes | None = None  # the secret of the QR code
        self.digits: str | None = None  # what the phone shows
        self.digits_ok = threading.Event()
        self.pair_starts: list[dict] = []
        self.pair_fails: list[str] = []  # the reasons a PC gave
        self.tamper: Callable[[dict], dict | None] = lambda msg: msg  # changes a PAIR message; None drops the link
        self.auth_ok_delay = 0.0
        self._listener: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._session: _Session | None = None
        self._stopping = threading.Event()

    @property
    def fingerprint(self) -> bytes:
        """F: the SHA-256 of this phone's certificate."""
        text = self.cert.read_text(encoding="ascii")
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(text[text.index("-----BEGIN CERTIFICATE"):])).digest()

    def start(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, self.port))
        listener.listen(4)
        listener.settimeout(0.2)
        self.port = listener.getsockname()[1]  # a later restart rebinds this same port
        self._listener = listener
        self._stopping.clear()
        self._accept_thread = threading.Thread(target=self._accept_loop, name="fakephone-accept", daemon=True)
        self._accept_thread.start()

    def _accept_loop(self) -> None:
        listener = self._listener
        while not self._stopping.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connections += 1
            session = _Session(self, conn)
            self.wires.append(session.wire)
            self._replace_session(session)

    def _replace_session(self, session: _Session) -> None:
        old, self._session = self._session, session
        if old is not None:
            old.close()
            old.thread.join(timeout=1.0)
        session.thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=1.0)
            self._accept_thread = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        session, self._session = self._session, None
        if session is not None:
            session.close()
            session.thread.join(timeout=1.0)
            if session.reader_thread is not None:
                session.reader_thread.join(timeout=1.0)


def probe(target: str, code: str = "1234", seconds: float = 3.0) -> None:
    host, _, port = target.rpartition(":")
    with socket.create_connection((host or "127.0.0.1", int(port)), timeout=5) as conn:
        conn.sendall(encode_json(MsgType.AUTH, {"code": code, "client": "phonecam-probe", "version": 1}))
        reader = FrameReader()
        names: list[str] = []
        deadline = time.monotonic() + seconds
        conn.settimeout(0.5)
        while time.monotonic() < deadline:
            try:
                data = conn.recv(65536)
            except socket.timeout:
                continue
            if not data:
                break
            names += [t.name for t, _ in reader.feed(data)]
    print(" ".join(names[:6]) + "...", f"({len(names)} messages in {seconds:g}s)")
    for name in dict.fromkeys(names):
        print(f"  {name}: {names.count(name)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=4747)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--code", default="1234")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--probe", metavar="HOST:PORT", help="connect to a server, send AUTH, print message types")
    args = parser.parse_args()
    if args.probe:
        probe(args.probe, args.code)
        return
    phone = FakePhone(args.code, args.width, args.height, args.fps, args.port, args.host)
    phone.start()
    print(f"fake phone listening on port {phone.port}, code {args.code} (Ctrl+C to stop)", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        phone.stop()


if __name__ == "__main__":
    main()
