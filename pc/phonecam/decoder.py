"""Decoder: VideoPacket (Annex-B H.264/HEVC) -> NV12 av.VideoFrame at the stream's native size.

Tries D3D11VA hardware decoding first and falls back to software; `.hw` reports the path in use.
Not thread-safe: call from a single thread.
"""

import logging

import av
from av.codec.hwaccel import HWAccel, hwdevices_available

from .protocol import VideoPacket

log = logging.getLogger("phonecam.decoder")

_CODECS = {"h264": "h264", "hevc": "hevc"}
_HW_DEVICE = "d3d11va"


class Decoder:
    def __init__(self) -> None:
        self._codec: str | None = None
        self._ctx: av.CodecContext | None = None
        self._hw = False
        self._need_key = True
        self._got_frame = False  # a frame has been decoded by the current context

    @property
    def hw(self) -> bool:
        """True when the hardware decoder is actually in use."""
        return self._hw

    def configure(self, codec: str, width: int, height: int) -> None:
        """(Re)create the codec context; decoding resumes at the next keyframe."""
        try:
            name = _CODECS[codec]
        except KeyError:
            raise ValueError(f"unsupported codec: {codec!r}") from None
        self._codec = name
        self._open(hw=True)
        log.info("configured %s %dx%d (%s)", name, width, height, "hardware" if self._hw else "software")

    def decode(self, pkt: VideoPacket) -> list[av.VideoFrame]:
        """Decode one access unit. Never raises: on error the packet is dropped and
        everything is skipped until the next keyframe."""
        if self._ctx is None:
            return []
        if pkt.keyframe:
            self._need_key = False
        elif self._need_key:
            return []
        try:
            return self._decode(pkt)
        except Exception as e:
            if self._hw and not self._got_frame:
                log.warning("hardware decode failed before first frame (%s); falling back to software", e)
                self._open(hw=False)
                if pkt.keyframe:
                    try:
                        frames = self._decode(pkt)
                        self._need_key = False  # keyframe decoded fine on the new context
                        return frames
                    except Exception as e2:
                        e = e2
            log.warning("dropping corrupt packet (%s); waiting for keyframe", e)
            self._need_key = True
            self._reset()
            return []

    # -- internals -------------------------------------------------------

    def _decode(self, pkt: VideoPacket) -> list[av.VideoFrame]:
        assert self._ctx is not None
        frames = [f.reformat(format="nv12") for f in self._ctx.decode(av.Packet(pkt.data))]
        if frames:
            self._got_frame = True
        return frames

    def _reset(self) -> None:
        """Drop decoder state (reference frames) after an error, keeping the hw/sw choice."""
        self._open(hw=self._hw)

    def _open(self, hw: bool) -> None:
        assert self._codec is not None
        self._need_key = True
        self._got_frame = False
        self._hw = False
        self._ctx = None
        if hw:
            try:
                if _HW_DEVICE not in hwdevices_available():
                    raise RuntimeError(f"{_HW_DEVICE} not supported by this FFmpeg build")
                ctx = av.CodecContext.create(
                    self._codec, "r", hwaccel=HWAccel(device_type=_HW_DEVICE, allow_software_fallback=False)
                )
                ctx.open()
                self._ctx, self._hw = ctx, True
                log.info("using hardware decoder (%s)", _HW_DEVICE)
                return
            except Exception as e:
                log.info("hardware decode unavailable (%s); using software", e)
        ctx = av.CodecContext.create(self._codec, "r")
        ctx.thread_type = "SLICE"  # no frame threading: it adds frames of latency
        ctx.open()
        self._ctx = ctx
