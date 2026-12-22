"""Output of NV12 frames to the Pixe11 virtual cameras.

- DirectShow camera (pc/native/pixe11-cam, a softcam build), registered once by pc/tools/install_vcam.ps1.
  Frames reach it through shared memory written by the DLL's sender API (scCreateCamera / scSendFrame),
  which takes top-down BGR24 at a size that is a multiple of 4.
- Windows (Media Foundation) camera (pc/native/pixe11-mfcam, Windows 11), installed by
  pc/tools/install_mfcam.ps1: what WhatsApp and the Camera app list. Frames go as NV12 into a buffer its
  media source creates (`MFOutput`).

install_vcam.ps1 installs both on Windows 11 (Windows lets one app at a time use a virtual camera, so
the DirectShow camera stays for several apps at once) and the DirectShow camera alone on Windows 10;
-WindowsCameraOnly drops the DirectShow one. `default_output()` sends to whichever are installed.
"""
from __future__ import annotations

import ctypes
import logging
import math
import os
import re
import threading
import time
from pathlib import Path

import av
import numpy as np

from . import appdata

log = logging.getLogger("phonecam.vcam")

CAMERA_NAME = "Pixe11"
_PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))


def _installed(new: Path, old: Path) -> Path:
    """The camera DLL in C:\\Program Files\\Pixe11, or one still in the folder of its old name (EyeX1) until
    install_vcam.ps1 moves it."""
    return old if old.exists() and not new.exists() else new


INSTALLED_DLL = _installed(_PROGRAM_FILES / "Pixe11" / "pixe11cam.dll", _PROGRAM_FILES / "EyeX1" / "eyex1cam.dll")
NOT_INSTALLED = "Pixe11 camera is not installed (run pc\\tools\\install_vcam.ps1)"
SWITCH_AFTER_S = 1.0  # nobody watching for this long: the camera may take a new size
OWN_CLOSE_S = 2.0  # after our own close the driver can refuse to open for a moment
RETRY_OWN_S = 0.1


class VirtualCamUnavailable(Exception):
    """The virtual camera could not be opened or written to."""


_dll: ctypes.CDLL | None = None
_dll_lock = threading.Lock()


def _load_dll() -> ctypes.CDLL:
    global _dll
    with _dll_lock:
        if _dll is None:
            if not INSTALLED_DLL.exists():
                raise VirtualCamUnavailable(NOT_INSTALLED)
            dll = ctypes.CDLL(str(INSTALLED_DLL))
            dll.scCreateCamera.restype = ctypes.c_void_p
            dll.scCreateCamera.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_float]
            dll.scSendFrame.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            dll.scDeleteCamera.argtypes = [ctypes.c_void_p]
            if hasattr(dll, "scIsConnected"):  # not in every installed version
                dll.scIsConnected.restype = ctypes.c_bool
                dll.scIsConnected.argtypes = [ctypes.c_void_p]
            _dll = dll
        return _dll


class Pixe11Camera:
    """One open Pixe11 camera of a fixed size. `send` takes an NV12 buffer of that size."""

    def __init__(self, width: int, height: int, fps: int):
        if width % 4 or height % 4:
            raise VirtualCamUnavailable(f"size {width}x{height} is not a multiple of 4")
        dll = _load_dll()
        # framerate 0: scSendFrame does not sleep; the pipeline already runs at the source's rate.
        handle = dll.scCreateCamera(width, height, 0.0)
        if not handle:
            raise VirtualCamUnavailable("Pixe11 camera is in use by another program")
        self._dll, self._handle = dll, handle
        self.width, self.height = width, height
        self.device = CAMERA_NAME

    @property
    def connected(self) -> bool:
        """Is an app watching the camera? False when the installed DLL cannot tell."""
        ask = getattr(self._dll, "scIsConnected", None)
        return bool(self._handle and ask and ask(self._handle))

    def send(self, frame_nv12: np.ndarray) -> None:
        frame = av.VideoFrame.from_ndarray(frame_nv12, format="nv12")
        bgr = frame.reformat(format="bgr24", src_colorspace="ITU709", src_color_range="MPEG").to_ndarray()
        bgr = np.ascontiguousarray(bgr)
        self._dll.scSendFrame(self._handle, bgr.ctypes.data)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            self._dll.scDeleteCamera(handle)


class _SizeFile:
    """The size an app watches, on disk for the next Pixe11 process. A write runs on its own thread, so no
    frame waits for the disk."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()  # one write at a time
        self._size: tuple[int, int] | None = None
        self._failed = False

    def read(self) -> tuple[int, int] | None:
        try:
            m = re.fullmatch(rb"(\d{2,4})x(\d{2,4})", self._path.read_bytes().strip())
        except OSError:
            return None
        size = (int(m[1]), int(m[2])) if m else None
        return size if size and all(n % 4 == 0 and 16 <= n <= 8192 for n in size) else None

    def write(self, size: tuple[int, int] | None) -> None:
        """None (no app watches any more) empties the file."""
        self._size = size
        try:  # not a daemon: a change just before the app quits is still saved
            threading.Thread(target=self._save, name="pixe11-camera-size").start()
        except RuntimeError as e:
            self._note_failure(e)

    def _save(self) -> None:
        with self._lock:
            size = self._size  # the newest one, so the last write is right in any order of the threads
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                # emptied and not deleted: Windows refuses to delete a file that a virus scanner has open
                self._path.write_text(f"{size[0]}x{size[1]}" if size else "", "ascii")
            except OSError as e:
                self._note_failure(e)

    def _note_failure(self, e: Exception) -> None:
        if not self._failed:
            self._failed = True
            log.warning("could not save the camera size: %s", e)


class VirtualCamOutput:
    """Opens the camera for the current frame size and retries a failed open at most every
    `retry_interval_s`. `send` and `close` may be called from different threads.

    An app that watches the camera cannot follow a change of size: its picture freezes. So while an app
    watches, the camera keeps its size (also over `close` and reopen) and the picture is fitted into it,
    with black bars. It takes the new size once nobody has watched for SWITCH_AFTER_S. With a `size_file`
    the size also survives a restart of Pixe11: an app that waits for the camera waits for that size."""

    def __init__(self, opener=Pixe11Camera, retry_interval_s: float = 5.0, clock=time.monotonic,
                 size_file: Path | None = None):
        self._opener = opener
        self._retry_interval_s = retry_interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._cam = None
        self._key: tuple[int, int] | None = None  # size of the open camera
        self._size_file = _SizeFile(size_file) if size_file is not None else None
        # size an app watches, kept through close() and, in the file, through a restart
        self._held: tuple[int, int] | None = self._size_file.read() if self._size_file is not None else None
        self._idle_since = 0.0  # when the camera was last opened or watched
        self._closed_at: float | None = None
        self._retry_at: float | None = None
        self._failed_at: float | None = None
        self._failure: str = ""
        self.device: str | None = None

    def send(self, frame_nv12: np.ndarray, w: int, h: int, fps: int) -> None:
        cw, ch = w - w % 4, h - h % 4  # the driver needs multiples of 4: crop the odd edge
        if (cw, ch) != (w, h):
            frame_nv12 = _crop_nv12(frame_nv12, w, h, cw, ch)
        with self._lock:
            if self._cam is not None:
                self._look_locked()
                if self._key != (cw, ch) and self._clock() - self._idle_since >= SWITCH_AFTER_S:
                    self._close_locked()
            if self._cam is None and not self._open(self._held or (cw, ch), fps):
                return  # the driver is still letting go of our last camera: drop this frame
            try:
                kw, kh = self._key
                if (kw, kh) != (cw, ch):
                    frame_nv12 = np.vstack(_fit_nv12(frame_nv12, cw, ch, kw, kh))
                kept = self._held is not None and (kw, kh) != (cw, ch)
                self.device = (f"{self._cam.device} (kept at {kw}x{kh} while an app uses it)" if kept
                               else self._cam.device)
                self._cam.send(frame_nv12)
            except Exception as e:
                self._close_locked()
                self._failed_at, self._failure = self._clock(), str(e)
                raise VirtualCamUnavailable(self._failure) from e

    def _look_locked(self) -> None:
        """Note whether an app watches the open camera. An error counts as not watched."""
        now = self._clock()
        try:
            watched = bool(self._cam.connected)
        except AttributeError:  # this camera cannot tell: nothing to wait for
            watched, self._idle_since = False, -math.inf
        except Exception:
            watched = False
        if watched:
            self._idle_since = now
            self._hold_locked(self._key)
        elif now - self._idle_since >= SWITCH_AFTER_S:
            self._hold_locked(None)

    def _hold_locked(self, size: tuple[int, int] | None) -> None:
        if size != self._held:
            self._held = size
            if self._size_file is not None:
                self._size_file.write(size)

    def _open(self, size: tuple[int, int], fps: int) -> bool:
        """False: refused just after our own close, so try again soon."""
        now = self._clock()
        if self._failed_at is not None and now - self._failed_at < self._retry_interval_s:
            raise VirtualCamUnavailable(self._failure)
        if self._retry_at is not None and now < self._retry_at:
            return False
        w, h = size
        try:
            cam = self._opener(width=w, height=h, fps=fps)
        except Exception as e:
            if self._closed_at is not None and now - self._closed_at < OWN_CLOSE_S:
                self._retry_at = now + RETRY_OWN_S
                return False
            self._failed_at, self._failure = now, str(e)
            raise VirtualCamUnavailable(self._failure) from e
        self._cam, self._key, self._idle_since = cam, size, now
        self._failed_at = self._retry_at = None
        log.info("virtual camera opened: %s %dx%d @ %d fps", cam.device, w, h, fps)
        return True

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._cam is None:
            self.device = None
            return
        self._look_locked()
        cam, self._cam, self._key, self.device = self._cam, None, None, None
        self._closed_at = self._clock()
        try:
            cam.close()
        except Exception:
            pass


# --- Media Foundation camera (Windows 11, pc/native/pixe11-mfcam) ------------------------------------
# The media source runs inside the Windows Frame Server and creates the shared frame buffer itself (an
# unelevated app cannot create Global\ objects); this side only opens it. Layout: SharedFrames.h and
# docs/superpowers/plans/2026-11-30-mf-virtual-camera.md ("Shared buffer design").

MF_INSTALLED_DLL = _installed(_PROGRAM_FILES / "Pixe11" / "mf" / "pixe11mfcam.dll",
                              _PROGRAM_FILES / "EyeX1" / "mf" / "eyex1mfcam.dll")
# the buffer's name is the installed DLL's: an install from before the rename still uses the EyeX1 name
MF_MAPPING = "Global\\EyeX1MF_Frames_v2" if MF_INSTALLED_DLL.name.startswith("eyex1") else "Global\\Pixe11MF_Frames_v2"
MF_DEVICE = "Pixe11 (Windows camera)"
MF_IDLE = "Pixe11 (no app using it)"
_MF_MAGIC = 0x45595832  # 'EYX2'
_MF_VERSION = 2
_MF_HEADER = 4096
_MF_SLOT = 1920 * 1080 * 3 // 2
_MF_SLOTS = 4  # a ring: the camera serves frames in order, absorbing bursts
_MF_TOTAL = _MF_HEADER + _MF_SLOTS * _MF_SLOT
# u32 indexes into the header
_H_MAGIC, _H_VERSION, _H_TOTAL = 0, 1, 2
_H_REQ_W, _H_REQ_H, _H_REQ_FPS, _H_SERVED = 5, 6, 7, 8
_H_APP_PID, _H_LATEST, _H_FRAME_ID = 12, 13, 14
_SLOT_HDR_BYTES = 32  # per slot at byte 64 + 32*i: seq, width, height, frame_id (u32), qpc (u64 at +16)

_FILE_MAP_WRITE = 0x0002
_FILE_MAP_READ = 0x0004


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenFileMappingW.restype = ctypes.c_void_p
    k.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.MapViewOfFile.restype = ctypes.c_void_p
    k.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
    k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    return k


class _Mapping:
    """An open view of the frame buffer: the header as u32 / i64 arrays and the raw bytes."""

    def __init__(self, name: str):
        self._k = _kernel32()
        self._handle = self._k.OpenFileMappingW(_FILE_MAP_READ | _FILE_MAP_WRITE, 0, name)
        if not self._handle:
            raise OSError(ctypes.get_last_error(), f"cannot open {name}")
        self._addr = self._k.MapViewOfFile(self._handle, _FILE_MAP_READ | _FILE_MAP_WRITE, 0, 0, _MF_TOTAL)
        if not self._addr:
            err = ctypes.get_last_error()
            self._k.CloseHandle(self._handle)
            raise OSError(err, f"cannot map {name}")
        raw = (ctypes.c_uint8 * _MF_TOTAL).from_address(self._addr)
        self.bytes = np.frombuffer(raw, dtype=np.uint8)
        self.u32 = self.bytes[:_MF_HEADER].view(np.uint32)
        self.i64 = self.bytes[:_MF_HEADER].view(np.int64)

    def qpc(self) -> int:
        t = ctypes.c_int64()
        self._k.QueryPerformanceCounter(ctypes.byref(t))
        return t.value

    def close(self) -> None:
        self.bytes = self.u32 = self.i64 = None
        self._k.UnmapViewOfFile(self._addr)
        self._k.CloseHandle(self._handle)


class MFOutput:
    """Sends NV12 frames to the Pixe11 Media Foundation camera. Each frame is written at the size the
    camera's client asked for (scaled and letterboxed when it differs). Until a client has opened the camera
    the buffer does not exist: `send` then retries the open at most every `retry_interval_s` and is otherwise
    a no-op."""

    def __init__(self, mapping: str = MF_MAPPING, retry_interval_s: float = 0.5, clock=time.monotonic):
        self._name = mapping
        self._retry_interval_s = retry_interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._map: _Mapping | None = None
        self._tried_at: float | None = None
        self._frame_id = 0
        self._served = -1
        self._served_at = 0.0
        self.device: str | None = MF_IDLE

    def send(self, frame_nv12: np.ndarray, w: int, h: int, fps: int) -> None:
        with self._lock:
            m = self._open_locked()
            if m is None:
                return
            rw, rh = int(m.u32[_H_REQ_W]), int(m.u32[_H_REQ_H])
            if not (0 < rw <= 1920 and 0 < rh <= 1080) or rw % 2 or rh % 2:
                return  # no client has asked for a size yet
            served, now = int(m.u32[_H_SERVED]), self._clock()
            if served != self._served:
                self._served, self._served_at = served, now
            self.device = MF_DEVICE if now - self._served_at < 2.0 else MF_IDLE
            try:
                y, uv = _fit_nv12(frame_nv12, w, h, rw, rh)
                self._write_locked(m, y, uv, rw, rh)
            except Exception as e:  # never let a bad frame or buffer stop the pipeline thread
                self._close_locked()
                raise VirtualCamUnavailable(f"Windows camera: {e}") from e

    def _open_locked(self) -> _Mapping | None:
        m = self._map
        if m is not None:
            if m.u32[_H_MAGIC] == _MF_MAGIC and m.u32[_H_VERSION] == _MF_VERSION and m.u32[_H_TOTAL] == _MF_TOTAL:
                return m
            self._close_locked()  # another layout: let go and reopen later
        now = self._clock()
        if self._tried_at is not None and now - self._tried_at < self._retry_interval_s:
            return None
        self._tried_at = now
        try:
            m = _Mapping(self._name)
        except OSError:
            return None
        if not (m.u32[_H_MAGIC] == _MF_MAGIC and m.u32[_H_VERSION] == _MF_VERSION and m.u32[_H_TOTAL] == _MF_TOTAL):
            m.close()
            return None
        self._map = m
        self._frame_id = int(m.u32[_H_FRAME_ID])  # continue the ids a previous run left there
        log.info("Windows camera buffer opened: %s", self._name)
        return m

    def _write_locked(self, m: _Mapping, y: np.ndarray, uv: np.ndarray, w: int, h: int) -> None:
        # order matters (the source checks it): seq odd -> planes -> size/id/qpc -> seq even -> frame_id -> latest
        self._frame_id = (self._frame_id + 1) & 0xFFFFFFFF or 1
        fid = self._frame_id
        slot = fid % _MF_SLOTS
        s = (64 + _SLOT_HDR_BYTES * slot) // 4
        m.u32[s] = (int(m.u32[s]) | 1)  # odd: being written
        base = _MF_HEADER + slot * _MF_SLOT
        m.bytes[base:base + w * h].reshape(h, w)[:] = y
        m.bytes[base + w * h:base + w * h * 3 // 2].reshape(h // 2, w)[:] = uv
        m.u32[s + 1], m.u32[s + 2], m.u32[s + 3] = w, h, fid
        m.i64[(64 + _SLOT_HDR_BYTES * slot + 16) // 8] = m.qpc()
        m.u32[s] = int(m.u32[s]) + 1  # even: complete
        m.u32[_H_APP_PID] = os.getpid()
        m.u32[_H_FRAME_ID] = fid
        m.u32[_H_LATEST] = slot

    def close(self) -> None:
        with self._lock:
            self._close_locked()
            self._tried_at = None

    def _close_locked(self) -> None:
        m, self._map = self._map, None
        self.device = MF_IDLE
        if m is not None:
            m.close()


def _fit_nv12(buf: np.ndarray, w: int, h: int, rw: int, rh: int) -> tuple[np.ndarray, np.ndarray]:
    """The Y and UV planes of `buf` (NV12, w x h) at exactly rw x rh: as is when the size matches, otherwise
    scaled to fit and centred on black."""
    w2, h2 = w - w % 2, h - h % 2
    if (w2, h2) == (rw, rh):
        return buf[:rh, :rw], buf[h:h + rh // 2, :rw]
    scale = min(rw / w2, rh / h2)
    sw, sh = max(2, int(w2 * scale) // 2 * 2), max(2, int(h2 * scale) // 2 * 2)
    src = np.ascontiguousarray(np.vstack([buf[:h2, :w2], buf[h:h + h2 // 2, :w2]]))
    small = av.VideoFrame.from_ndarray(src, format="nv12").reformat(width=sw, height=sh, format="nv12").to_ndarray()
    y = np.full((rh, rw), 16, np.uint8)
    uv = np.full((rh // 2, rw), 128, np.uint8)
    x0, y0 = (rw - sw) // 4 * 2, (rh - sh) // 4 * 2
    y[y0:y0 + sh, x0:x0 + sw] = small[:sh]
    uv[y0 // 2:y0 // 2 + sh // 2, x0:x0 + sw] = small[sh:sh + sh // 2]
    return y, uv


class VirtualCamOutputs:
    """Sends every frame to several outputs (the DirectShow camera and the Windows camera). Each fails on
    its own; `send` raises only when all of them fail."""

    def __init__(self, outputs: list):
        self._outputs = outputs

    @property
    def device(self) -> str | None:
        names = [o.device for o in self._outputs if o.device]
        return ", ".join(names) or None

    def send(self, frame_nv12: np.ndarray, w: int, h: int, fps: int) -> None:
        errors = []
        for o in self._outputs:
            try:
                o.send(frame_nv12, w, h, fps)
            except VirtualCamUnavailable as e:
                errors.append(str(e))
        if errors and len(errors) == len(self._outputs):
            raise VirtualCamUnavailable("; ".join(errors))

    def close(self) -> None:
        for o in self._outputs:
            o.close()


MF_LISTED_AS = "Pixe11 (Windows Virtual Camera)"  # Windows adds the suffix everywhere but the Camera app


def apps_hint(name: str) -> str:
    """Where the camera shows up, for the camera card. Matches what `default_output` sends to."""
    ds, mf = INSTALLED_DLL.exists(), MF_INSTALLED_DLL.exists()
    if mf and ds:
        return (f"Shows as “{name}” in Zoom, Meet, Teams and OBS, and as “{MF_LISTED_AS}” in WhatsApp "
                f"(“{name}” in the Camera app)")
    if mf:
        return f"Pick “{MF_LISTED_AS}” in WhatsApp, Zoom, Meet, Teams and OBS (“{name}” in the Camera app)"
    return f"Shows as “{name}” in Zoom, Meet, Teams and OBS"


def camera_size_file() -> Path:
    """Where Pixe11 keeps the size that a call app watches, for its next start."""
    return appdata.data_dir() / "camera-size.txt"


def default_output():
    """Sends to the cameras that are installed: the Windows (Media Foundation) camera, the DirectShow
    camera, or both. With neither, the DirectShow output reports that Pixe11 is not installed."""
    outputs = []
    if INSTALLED_DLL.exists():
        outputs.append(VirtualCamOutput(size_file=camera_size_file()))
    if MF_INSTALLED_DLL.exists():
        outputs.append(MFOutput())
    if len(outputs) == 1:
        return outputs[0]
    return VirtualCamOutputs(outputs) if outputs else VirtualCamOutput(size_file=camera_size_file())


def _crop_nv12(buf: np.ndarray, w: int, h: int, cw: int, ch: int) -> np.ndarray:
    y = buf[:h, :cw][:ch]
    uv = buf[h:h + h // 2, :cw][:ch // 2]
    return np.ascontiguousarray(np.vstack([y, uv]))
