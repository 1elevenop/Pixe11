"""PhoneCam wire protocol: framing and VIDEO/AUDIO payload packing.

Frame: ``type:u8 | len:u32 big-endian | payload`` (max payload 8 MiB).
See ``protocol.md`` at the repo root; golden vectors in ``protocol/vectors.json``.
"""

import json
import struct
from dataclasses import dataclass
from enum import IntEnum

MAX_PAYLOAD = 8 * 1024 * 1024
_HEADER = struct.Struct(">BI")
_VIDEO_HEAD = struct.Struct(">Bq")
_AUDIO_HEAD = struct.Struct(">q")
_KEYFRAME_BIT = 0x01


class ProtocolError(Exception):
    pass


class MsgType(IntEnum):
    HELLO = 1
    AUTH = 2
    AUTH_OK = 3
    AUTH_FAIL = 4
    VIDEO = 5
    AUDIO = 6
    CONTROL = 7
    STATUS = 8
    CONFIG = 9
    PAIR = 10  # only inside TLS


def encode(t: MsgType, payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError(f"payload too large: {len(payload)}")
    return _HEADER.pack(int(t), len(payload)) + payload


def encode_json(t: MsgType, obj: dict) -> bytes:
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return encode(t, body)


class FrameReader:
    """Incremental frame parser; buffers partial input between feeds."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[MsgType, bytes]]:
        self._buf += data
        out: list[tuple[MsgType, bytes]] = []
        while len(self._buf) >= _HEADER.size:
            raw_type, length = _HEADER.unpack_from(self._buf)
            try:
                t = MsgType(raw_type)
            except ValueError:
                raise ProtocolError(f"unknown message type {raw_type}") from None
            if length > MAX_PAYLOAD:
                raise ProtocolError(f"payload too large: {length}")
            end = _HEADER.size + length
            if len(self._buf) < end:
                break
            out.append((t, bytes(self._buf[_HEADER.size : end])))
            del self._buf[:end]
        return out


@dataclass(frozen=True)
class VideoPacket:
    keyframe: bool
    pts_us: int
    data: bytes


@dataclass(frozen=True)
class AudioPacket:
    pts_us: int
    pcm: bytes


def pack_video(keyframe: bool, pts_us: int, data: bytes) -> bytes:
    flags = _KEYFRAME_BIT if keyframe else 0
    return _VIDEO_HEAD.pack(flags, pts_us) + data


def unpack_video(p: bytes) -> VideoPacket:
    if len(p) < _VIDEO_HEAD.size:
        raise ProtocolError("video payload too short")
    flags, pts_us = _VIDEO_HEAD.unpack_from(p)
    return VideoPacket(bool(flags & _KEYFRAME_BIT), pts_us, bytes(p[_VIDEO_HEAD.size :]))


def pack_audio(pts_us: int, pcm: bytes) -> bytes:
    return _AUDIO_HEAD.pack(pts_us) + pcm


def unpack_audio(p: bytes) -> AudioPacket:
    if len(p) < _AUDIO_HEAD.size:
        raise ProtocolError("audio payload too short")
    (pts_us,) = _AUDIO_HEAD.unpack_from(p)
    return AudioPacket(pts_us, bytes(p[_AUDIO_HEAD.size :]))
