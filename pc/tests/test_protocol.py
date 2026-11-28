import json
import struct
from pathlib import Path

import pytest

from phonecam.protocol import (
    AudioPacket,
    FrameReader,
    MsgType,
    ProtocolError,
    VideoPacket,
    encode,
    encode_json,
    pack_audio,
    pack_video,
    unpack_audio,
    unpack_video,
)

VECTORS = json.loads(
    (Path(__file__).resolve().parents[2] / "protocol" / "vectors.json").read_text()
)


@pytest.mark.parametrize("v", VECTORS, ids=[v["name"] for v in VECTORS])
def test_vectors_roundtrip(v):
    t = MsgType(v["type"])
    payload = bytes.fromhex(v["payload_hex"])
    frame = bytes.fromhex(v["frame_hex"])
    assert encode(t, payload) == frame
    assert FrameReader().feed(frame) == [(t, payload)]


def test_partial_reads():
    stream = b"".join(
        bytes.fromhex(v["frame_hex"]) for v in (VECTORS[0], VECTORS[2])
    )
    reader = FrameReader()
    out = []
    for i in range(len(stream)):
        out.extend(reader.feed(stream[i : i + 1]))
    assert out == [
        (MsgType(VECTORS[0]["type"]), bytes.fromhex(VECTORS[0]["payload_hex"])),
        (MsgType(VECTORS[2]["type"]), bytes.fromhex(VECTORS[2]["payload_hex"])),
    ]


def test_multiple_frames_in_one_feed():
    data = encode(MsgType.AUTH_OK, b"") + encode(MsgType.CONTROL, b"{}")
    assert FrameReader().feed(data) == [
        (MsgType.AUTH_OK, b""),
        (MsgType.CONTROL, b"{}"),
    ]


def test_oversize_rejected():
    header = struct.pack(">BI", MsgType.VIDEO, 8 * 1024 * 1024 + 1)
    with pytest.raises(ProtocolError):
        FrameReader().feed(header)


def test_max_size_accepted():
    payload = bytes(8 * 1024 * 1024)
    assert FrameReader().feed(encode(MsgType.AUDIO, payload)) == [
        (MsgType.AUDIO, payload)
    ]


def test_unknown_type_rejected():
    with pytest.raises(ProtocolError):
        FrameReader().feed(struct.pack(">BI", 200, 0))


def test_encode_oversize_rejected():
    with pytest.raises(ProtocolError):
        encode(MsgType.VIDEO, bytes(8 * 1024 * 1024 + 1))


def test_encode_json_matches_hello_vector():
    v = VECTORS[0]
    obj = {"model": "Test Phone", "protocol": 1}
    assert encode_json(MsgType.HELLO, obj) == bytes.fromhex(v["frame_hex"])


def test_video_pack_roundtrip():
    data = b"\x00\x00\x00\x01e"
    assert unpack_video(pack_video(True, 123456, data)) == VideoPacket(
        True, 123456, data
    )


def test_video_delta_flag():
    assert unpack_video(pack_video(False, -5, b"x")) == VideoPacket(False, -5, b"x")


def test_audio_pack_roundtrip():
    pcm = b"\x01\x00\xff\xff"
    assert unpack_audio(pack_audio(10000, pcm)) == AudioPacket(10000, pcm)


def test_short_packets_rejected():
    with pytest.raises(ProtocolError):
        unpack_video(b"\x01\x00")
    with pytest.raises(ProtocolError):
        unpack_audio(b"\x00")
