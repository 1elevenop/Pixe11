"""USB tethering: a phone on the cable as a network adapter, with no developer mode and no adb.

With "USB tethering" on, Windows gets an RNDIS or NCM network adapter and the phone is its gateway. The phone
app listens on TCP 4747 on every interface, so the gateway's address is all the PC needs. mDNS can't find it:
the browser starts before that adapter exists, and the phone's address there may change with every replug.

`TetherWatcher` polls Windows' adapter list on its own thread and reports the phones, and whether Windows now
sends the PC's internet through one of them (that may be mobile data). `prefer_other_internet` puts that right
by giving the phone's adapter a high metric; the video still goes over the cable. Nothing here touches Qt.
"""
from __future__ import annotations

import ctypes
import logging
import re
import socket
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .usb import PHONE_PORT

log = logging.getLogger("phonecam.tether")

POLL_S = 2.0
RECHECK_S = 10.0       # a phone that answered is asked again this often: each check costs it a thread
PROBE_TIMEOUT_S = 0.5
LOW_PRIORITY_METRIC = 5000  # Windows gives real adapters 5-100; the lowest total wins
ENABLED = True  # tests switch the polling off (conftest.py)

_TETHER = re.compile(r"remote ndis|rndis|ncm", re.IGNORECASE)
_NO_ADDRESS = ("", "0.0.0.0", "255.255.255.255")


@dataclass(frozen=True)
class Adapter:
    description: str
    index: int
    address: str
    gateway: str
    dhcp_server: str


@dataclass(frozen=True)
class TetheredPhone:
    host: str
    index: int       # Windows' interface index
    listening: bool  # Pixe11 on the phone answers on port 4747


@dataclass(frozen=True)
class TetherState:
    phones: tuple[TetheredPhone, ...] = ()
    internet_index: int | None = None  # the phone's adapter, when it carries the internet and another could


class _IpAddrString(ctypes.Structure):
    pass


_IpAddrString._fields_ = [("next", ctypes.POINTER(_IpAddrString)), ("address", ctypes.c_char * 16),
                          ("mask", ctypes.c_char * 16), ("context", ctypes.c_uint32)]


class _IpAdapterInfo(ctypes.Structure):
    pass


_IpAdapterInfo._fields_ = [
    ("next", ctypes.POINTER(_IpAdapterInfo)), ("combo_index", ctypes.c_uint32), ("name", ctypes.c_char * 260),
    ("description", ctypes.c_char * 132), ("address_length", ctypes.c_uint32), ("mac", ctypes.c_ubyte * 8),
    ("index", ctypes.c_uint32), ("type", ctypes.c_uint32), ("dhcp_enabled", ctypes.c_uint32),
    ("current_address", ctypes.POINTER(_IpAddrString)), ("addresses", _IpAddrString), ("gateways", _IpAddrString),
    ("dhcp_server", _IpAddrString), ("have_wins", ctypes.c_int), ("primary_wins", _IpAddrString),
    ("secondary_wins", _IpAddrString), ("lease_obtained", ctypes.c_int64), ("lease_expires", ctypes.c_int64)]

_ERROR_BUFFER_OVERFLOW = 111
_ERROR_NO_DATA = 232


def adapters() -> list[Adapter]:
    """Windows' IPv4 network adapters; [] on another system or an error."""
    if sys.platform != "win32":
        return []
    get = ctypes.WinDLL("iphlpapi").GetAdaptersInfo
    size = ctypes.c_uint32(16 * ctypes.sizeof(_IpAdapterInfo))
    for _ in range(3):  # the list may grow between two calls
        buf = ctypes.create_string_buffer(size.value)
        result = get(buf, ctypes.byref(size))
        if result != _ERROR_BUFFER_OVERFLOW:
            break
    if result != 0:
        if result != _ERROR_NO_DATA:
            log.info("GetAdaptersInfo failed (%d)", result)
        return []
    found = []
    node = ctypes.cast(buf, ctypes.POINTER(_IpAdapterInfo))
    while node:
        a = node.contents
        found.append(Adapter(a.description.decode("latin-1"), a.index, a.addresses.address.decode("ascii", "replace"),
                             a.gateways.address.decode("ascii", "replace"),
                             a.dhcp_server.address.decode("ascii", "replace")))
        node = a.next
    return found


def best_route_index() -> int | None:
    """The interface Windows uses for the internet now (a route lookup: nothing is sent), or None."""
    if sys.platform != "win32":
        return None
    index = ctypes.c_uint32()
    result = ctypes.WinDLL("iphlpapi").GetBestInterface(ctypes.c_uint32(0x08080808), ctypes.byref(index))
    return index.value if result == 0 else None


def tethered(found: list[Adapter]) -> list[tuple[str, int]]:
    """[(phone address, interface index)] for the USB tethering adapters that are up."""
    out = []
    for a in found:
        if a.address in _NO_ADDRESS or not _TETHER.search(a.description):
            continue
        host = next((h for h in (a.gateway, a.dhcp_server) if h not in _NO_ADDRESS), None)
        if host is not None:
            out.append((host, a.index))
    return out


def internet_index(found: list[Adapter], best: int | None) -> int | None:
    """The tethering adapter that carries the PC's internet although another adapter could, else None."""
    phones = {index for _, index in tethered(found)}
    other = any(a.index not in phones and a.address not in _NO_ADDRESS and a.gateway not in _NO_ADDRESS
                for a in found)
    return best if other and best in phones else None


def phone_listening(host: str, port: int = PHONE_PORT, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """True when something accepts on the phone app's port. No code is sent, so none is counted as wrong."""
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _run_elevated(exe: str, arguments: str) -> int:
    shell = ctypes.WinDLL("shell32").ShellExecuteW
    shell.restype = ctypes.c_void_p  # an HINSTANCE
    return shell(None, "runas", exe, arguments, None, 0) or 0


def prefer_other_internet(index: int, run: Callable[[str, str], int] = _run_elevated) -> bool:
    """Asks Windows (one UAC prompt, which this waits for) to use that adapter last for the internet.

    False when the prompt was refused. True only means the command started: the next poll shows the effect."""
    command = (f"Get-NetIPInterface -InterfaceIndex {int(index)} | "
               f"Set-NetIPInterface -InterfaceMetric {LOW_PRIORITY_METRIC}")
    result = run("powershell.exe", f'-NoProfile -NonInteractive -WindowStyle Hidden -Command "{command}"')
    if result <= 32:  # ShellExecute's way of saying it failed
        log.info("changing the metric of interface %d was refused (%d)", index, result)
        return False
    return True


class TetherWatcher:
    """Polls the adapters every POLL_S while enabled; calls `on_change(TetherState)` from its thread when
    something changes. With `probe` off (while streaming) phones keep their last answer and aren't asked."""

    def __init__(self, on_change: Callable[[TetherState], None],
                 list_adapters: Callable[[], list[Adapter]] = adapters,
                 best_index: Callable[[], int | None] = best_route_index,
                 listening: Callable[[str], bool] = phone_listening, poll_s: float = POLL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._on_change = on_change
        self._list_adapters = list_adapters
        self._best_index = best_index
        self._listening = listening
        self._poll_s = poll_s
        self._clock = clock
        self._answers: dict[str, tuple[bool, float]] = {}  # host -> (listening, when asked)
        self._last = TetherState()
        self._probe = True
        self._wake = threading.Event()
        self._enabled = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None and ENABLED:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="pixe11-tether", daemon=True)
            self._thread.start()

    def set_enabled(self, enabled: bool, probe: bool = True) -> None:
        self._probe = probe
        if enabled:
            self._enabled.set()
            self._wake.set()
        else:
            self._enabled.clear()

    def poll_now(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    # internals ------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._enabled.is_set():
                try:
                    self._poll()
                except Exception:
                    log.exception("tethering poll failed")
            self._wake.wait(self._poll_s)
            self._wake.clear()

    def _answers_now(self, host: str) -> bool:
        ok, asked = self._answers.get(host, (False, None))
        if self._probe and not (ok and self._clock() - asked < RECHECK_S):
            ok = self._listening(host)
            self._answers[host] = (ok, self._clock())
        return ok

    def _poll(self) -> None:
        found = self._list_adapters()
        links = tethered(found)
        self._answers = {h: a for h, a in self._answers.items() if h in {host for host, _ in links}}
        phones = tuple(TetheredPhone(host, index, self._answers_now(host)) for host, index in links)
        state = TetherState(phones, internet_index(found, self._best_index()) if links else None)
        if state != self._last and not self._stop.is_set():
            self._last = state
            self._on_change(state)
