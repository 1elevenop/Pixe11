import json
import socket
import time

from phonecam.protocol import FrameReader, MsgType, encode_json, unpack_video
from tools.fake_phone import FakePhone


class Client:
    def __init__(self, port: int, code: str = "1234") -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.reader = FrameReader()
        self.pending: list[tuple[MsgType, bytes]] = []
        self.sock.sendall(encode_json(MsgType.AUTH, {"code": code, "client": "test", "version": 1}))

    def next(self) -> tuple[MsgType, bytes] | None:
        """Next message, or None on EOF."""
        while not self.pending:
            data = self.sock.recv(65536)
            if not data:
                return None
            self.pending += self.reader.feed(data)
        return self.pending.pop(0)

    def next_of(self, wanted: MsgType, limit: int = 400) -> bytes:
        for _ in range(limit):
            msg = self.next()
            assert msg is not None, "connection closed"
            if msg[0] == wanted:
                return msg[1]
        raise AssertionError(f"no {wanted.name} within {limit} messages")

    def close(self) -> None:
        self.sock.close()


def test_right_code_gets_session_then_annexb_keyframe(fake_phone):
    client = Client(fake_phone.port)
    try:
        assert client.next()[0] == MsgType.AUTH_OK
        hello = client.next()
        assert hello[0] == MsgType.HELLO
        assert json.loads(hello[1]) == {"cameras": [{"id": "0", "facing": "back"}]}
        config = client.next()
        assert config[0] == MsgType.CONFIG
        assert json.loads(config[1]) == {"codec": "h264", "width": 1280, "height": 720, "fps": 30, "bitrate_kbps": 4000}
        video = unpack_video(client.next_of(MsgType.VIDEO))
        assert video.keyframe
        assert video.data.startswith((b"\x00\x00\x00\x01", b"\x00\x00\x01"))
        assert (video.data[4] & 0x1F) == 7  # SPS first
    finally:
        client.close()
    assert fake_phone.connections == 1


def test_wrong_code_gets_auth_fail_then_eof(fake_phone):
    client = Client(fake_phone.port, code="0000")
    try:
        msg = client.next()
        assert msg[0] == MsgType.AUTH_FAIL
        assert json.loads(msg[1]) == {"reason": "bad_code"}
        assert client.next() is None
    finally:
        client.close()
    assert fake_phone.connections == 1


def test_keyframe_control_forces_keyframe_and_is_recorded(fake_phone):
    client = Client(fake_phone.port)
    try:
        client.next_of(MsgType.CONFIG)
        assert unpack_video(client.next_of(MsgType.VIDEO)).keyframe
        # Drain until a delta frame shows up, then request a keyframe.
        while unpack_video(client.next_of(MsgType.VIDEO)).keyframe:
            pass
        client.sock.sendall(encode_json(MsgType.CONTROL, {"cmd": "keyframe"}))
        for _ in range(60):
            if unpack_video(client.next_of(MsgType.VIDEO)).keyframe:
                break
        else:
            raise AssertionError("no keyframe after keyframe command")
    finally:
        client.close()
    assert {"cmd": "keyframe"} in fake_phone.controls


def test_stream_control_sends_new_config(fake_phone):
    client = Client(fake_phone.port)
    try:
        client.next_of(MsgType.CONFIG)
        client.sock.sendall(
            encode_json(
                MsgType.CONTROL,
                {"cmd": "stream", "width": 640, "height": 360, "fps": 30, "bitrate_kbps": 2000, "codec": "h264"},
            )
        )
        config = json.loads(client.next_of(MsgType.CONFIG))
        assert (config["width"], config["height"]) == (640, 360)
    finally:
        client.close()


def test_stop_then_start_keeps_the_same_port():
    phone = FakePhone()
    phone.start()
    port = phone.port
    assert port != 0
    client = Client(port)
    client.next_of(MsgType.CONFIG)
    began = time.monotonic()
    phone.stop()
    assert time.monotonic() - began < 2.0
    while client.next() is not None:  # stop() drops the connection: stream ends in EOF
        pass
    client.close()
    phone.start()
    try:
        assert phone.port == port
        again = Client(port)
        try:
            assert again.next()[0] == MsgType.AUTH_OK
        finally:
            again.close()
    finally:
        phone.stop()
