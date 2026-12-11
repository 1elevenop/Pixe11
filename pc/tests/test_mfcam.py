"""The app side of the Windows (Media Foundation) camera buffer: phonecam.vcam.MFOutput.

A fake media source creates a Local\\ mapping with the same layout as pc/native/pixe11-mfcam/src/SharedFrames.h
(the C++ reader side is tested by pixe11mftest.exe)."""
import ctypes
import itertools
import os

import numpy as np
import pytest

from phonecam import vcam
from phonecam.vcam import MF_DEVICE, MF_IDLE, MFOutput, VirtualCamOutputs, VirtualCamUnavailable

_names = itertools.count()


class FakeSource:
    """Creates the buffer the way the media source does and reads back what the app wrote."""

    def __init__(self, req=(1920, 1080, 30), magic=0x45595832, version=2):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileMappingW.restype = ctypes.c_void_p
        k.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                         ctypes.c_uint32, ctypes.c_wchar_p]
        k.MapViewOfFile.restype = ctypes.c_void_p
        k.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
        k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        self.k = k
        self.name = f"Local\\Pixe11MF_PyTest_{os.getpid()}_{next(_names)}"
        self.handle = k.CreateFileMappingW(ctypes.c_void_p(-1), None, 0x04, 0, vcam._MF_TOTAL, self.name)
        self.addr = k.MapViewOfFile(self.handle, 0x0006, 0, 0, vcam._MF_TOTAL)
        raw = (ctypes.c_uint8 * vcam._MF_TOTAL).from_address(self.addr)
        self.bytes = np.frombuffer(raw, dtype=np.uint8)
        self.u32 = self.bytes[:4096].view(np.uint32)
        self.i64 = self.bytes[:4096].view(np.int64)
        self.u32[0], self.u32[1], self.u32[2], self.u32[3] = magic, version, vcam._MF_TOTAL, 4096
        self.u32[4] = vcam._MF_SLOT
        self.request(*req)

    def request(self, w, h, fps):
        self.u32[5], self.u32[6], self.u32[7] = w, h, fps

    def slot(self, i):
        s = (64 + 32 * i) // 4
        seq, w, h, fid = (int(v) for v in self.u32[s:s + 4])
        qpc = int(self.i64[(64 + 32 * i + 16) // 8])
        base = 4096 + i * vcam._MF_SLOT
        y = self.bytes[base:base + w * h].reshape(h, w) if w else None
        uv = self.bytes[base + w * h:base + w * h * 3 // 2].reshape(h // 2, w) if w else None
        return dict(seq=seq, w=w, h=h, id=fid, qpc=qpc, y=y, uv=uv)

    def close(self):
        self.k.UnmapViewOfFile(self.addr)
        self.k.CloseHandle(self.handle)


@pytest.fixture
def source():
    s = FakeSource()
    yield s
    s.close()


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def nv12(w, h, y=100, uv=60):
    buf = np.empty((h * 3 // 2, w), np.uint8)
    buf[:h], buf[h:] = y, uv
    return buf


def test_no_buffer_yet_is_a_quiet_no_op_with_throttled_retries(monkeypatch):
    opened = []
    real = vcam._Mapping

    def counting(name):
        opened.append(name)
        return real(name)

    monkeypatch.setattr(vcam, "_Mapping", counting)
    clock = Clock()
    out = MFOutput(mapping="Local\\Pixe11MF_DoesNotExist", clock=clock)
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    clock.t = 0.6
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    assert len(opened) == 2  # once at 0 s, again after the 0.5 s retry interval
    assert out.device == MF_IDLE


def test_writes_frames_in_order_around_the_ring(source):
    out = MFOutput(mapping=source.name)
    out.send(nv12(1920, 1080, y=10, uv=20), 1920, 1080, 30)
    out.send(nv12(1920, 1080, y=30, uv=40), 1920, 1080, 30)
    a, b = source.slot(1), source.slot(2)  # frame n -> slot n % 4
    assert (a["id"], b["id"]) == (1, 2)
    assert a["seq"] % 2 == 0 and b["seq"] % 2 == 0 and a["seq"] > 0
    assert (a["w"], a["h"]) == (1920, 1080)
    assert (a["y"] == 10).all() and (a["uv"] == 20).all()
    assert (b["y"] == 30).all() and (b["uv"] == 40).all()
    assert 0 < a["qpc"] <= b["qpc"]
    assert int(source.u32[13]) == 2 and int(source.u32[14]) == 2  # latest slot, frame_id
    assert int(source.u32[12]) == os.getpid()


def test_follows_the_requested_size_with_letterbox(source):
    out = MFOutput(mapping=source.name)
    source.request(1280, 720, 30)
    out.send(nv12(1920, 1080, y=200, uv=90), 1920, 1080, 30)  # same aspect: scaled to fill
    s = source.slot(1)
    assert (s["w"], s["h"]) == (1280, 720)
    assert abs(int(s["y"][360, 640]) - 200) <= 2 and (s["y"] > 150).all()

    source.request(1920, 1080, 30)
    out.send(nv12(1440, 1080, y=200, uv=90), 1440, 1080, 30)  # 4:3 into 16:9: black bars left and right
    s = source.slot(2)
    assert (s["w"], s["h"]) == (1920, 1080)
    assert (s["y"][:, :200] == 16).all() and (s["y"][:, -200:] == 16).all()
    assert (s["uv"][:, :200] == 128).all()
    assert abs(int(s["y"][540, 960]) - 200) <= 2


def test_strided_and_odd_sized_frames(source):
    out = MFOutput(mapping=source.name)
    big = nv12(2000, 1080, y=77, uv=33)
    view = big[:, :1920]  # not contiguous: a row stride of 2000
    out.send(view, 1920, 1080, 30)
    s = source.slot(1)
    assert (s["y"] == 77).all() and (s["uv"] == 33).all()

    out.send(nv12(1281, 721), 1281, 721, 30)  # odd edges are cropped before scaling
    assert source.slot(2)["w"] == 1920


def test_wrong_layout_is_left_alone():
    s = FakeSource(magic=0x12345678)
    try:
        out = MFOutput(mapping=s.name)
        out.send(nv12(1920, 1080), 1920, 1080, 30)
        assert s.slot(1)["id"] == 0 and int(s.u32[14]) == 0
        assert out.device == MF_IDLE
    finally:
        s.close()


def test_no_size_requested_yet_writes_nothing(source):
    source.request(0, 0, 0)
    out = MFOutput(mapping=source.name)
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    assert int(source.u32[14]) == 0


def test_device_says_whether_an_app_is_watching(source):
    clock = Clock()
    out = MFOutput(mapping=source.name, clock=clock)
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    assert out.device == MF_DEVICE  # first sight of the counter
    clock.t = 3.0
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    assert out.device == MF_IDLE  # `served` hasn't moved for over 2 s
    source.u32[8] += 1
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    assert out.device == MF_DEVICE


def test_frame_ids_continue_after_reopening(source):
    out = MFOutput(mapping=source.name)
    out.send(nv12(1920, 1080), 1920, 1080, 30)
    out.close()
    out2 = MFOutput(mapping=source.name)
    out2.send(nv12(1920, 1080), 1920, 1080, 30)
    assert int(source.u32[14]) == 2


class Out:
    def __init__(self, device, fail=False):
        self.device, self.fail, self.frames, self.closed = device, fail, 0, 0

    def send(self, *a):
        if self.fail:
            raise VirtualCamUnavailable(f"{self.device} broken")
        self.frames += 1

    def close(self):
        self.closed += 1


def test_fan_out_fails_only_when_every_output_fails():
    a, b = Out("A"), Out("B", fail=True)
    both = VirtualCamOutputs([a, b])
    both.send(nv12(4, 4), 4, 4, 30)
    assert a.frames == 1
    a.fail = True
    with pytest.raises(VirtualCamUnavailable, match="A broken; B broken"):
        both.send(nv12(4, 4), 4, 4, 30)
    assert both.device == "A, B"
    both.close()
    assert a.closed == b.closed == 1


def _installed(monkeypatch, tmp_path, ds: bool, mf: bool) -> None:
    for attr, name, on in (("INSTALLED_DLL", "pixe11cam.dll", ds), ("MF_INSTALLED_DLL", "pixe11mfcam.dll", mf)):
        path = tmp_path / name
        if on:
            path.write_bytes(b"")
        elif path.exists():
            path.unlink()
        monkeypatch.setattr(vcam, attr, path)


@pytest.mark.parametrize("ds,mf", [(False, False), (True, False), (False, True), (True, True)])
def test_default_output_follows_what_is_installed(monkeypatch, tmp_path, ds, mf):
    _installed(monkeypatch, tmp_path, ds, mf)
    out = vcam.default_output()
    if ds and mf:
        assert isinstance(out, VirtualCamOutputs) and MF_IDLE in (out.device or "")
    elif mf:
        assert isinstance(out, MFOutput)
    else:  # DirectShow alone, or nothing: the DirectShow output says "not installed"
        assert isinstance(out, vcam.VirtualCamOutput)


def test_apps_hint_names_the_cameras_that_are_installed(monkeypatch, tmp_path):
    _installed(monkeypatch, tmp_path, ds=True, mf=False)
    assert "WhatsApp" not in vcam.apps_hint("Pixe11")
    _installed(monkeypatch, tmp_path, ds=False, mf=True)
    hint = vcam.apps_hint("Pixe11")
    assert "WhatsApp" in hint and "Zoom" in hint and vcam.MF_LISTED_AS in hint
    _installed(monkeypatch, tmp_path, ds=True, mf=True)
    assert "“Pixe11” in Zoom" in vcam.apps_hint("Pixe11")
