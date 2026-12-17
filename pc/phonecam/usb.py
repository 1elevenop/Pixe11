"""USB cable mode: phones on a USB cable, reached through adb's port forward.

The phone app listens on TCP 4747 on every interface, so `adb forward tcp:P tcp:4747` makes it reachable at
127.0.0.1:P with no Wi-Fi. `UsbWatcher` polls `adb devices -l` on its own thread, forwards a local port for
each phone that allows USB debugging, and reports the list. A phone keeps its local port for the session,
so a client reconnecting after a replug finds it again once the forward is restored.

adb is looked for in Pixe11's own copy (`%LOCALAPPDATA%\\Pixe11\\platform-tools`, fetched on request by
`download_adb`), then PATH, then the Android SDK folders. Pixe11 does not ship adb: it comes from Google's
platform-tools download. Nothing here touches Qt.
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .appdata import data_dir

log = logging.getLogger("phonecam.usb")

PHONE_PORT = 4747
POLL_S = 2.0
ADB_TIMEOUT_S = 10.0
PLATFORM_TOOLS_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
ADB_FILES = ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "libwinpthread-1.dll", "NOTICE.txt")
ENABLED = True  # tests switch the adb polling off (conftest.py)
ADDRESS_PREFIX = "usb:"  # an address field of "usb:<serial>" means that phone on the cable

# adb's device states that mean "plugged in, but not usable yet", with what the user should do.
STATE_HINTS = {
    "unauthorized": "unlock the phone and tap Allow on \"Allow USB debugging?\"",
    "offline": "unplug the cable and plug it in again",
    "no permissions": "unplug the cable and plug it in again",
    "authorizing": "unlock the phone and tap Allow on \"Allow USB debugging?\"",
}
ENABLE_HINT = ("To use a USB cable, turn on USB debugging on the phone: Settings › About phone › tap Build number "
               "7 times, then Settings › Developer options › USB debugging.")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class UsbPhone:
    serial: str
    model: str          # "Redmi Note 8 Pro", or the serial when adb gives no model
    state: str          # adb's state: "device" when usable
    port: int | None    # the local port forwarded to the phone's 4747, when usable

    @property
    def ready(self) -> bool:
        return self.state == "device" and self.port is not None

    @property
    def hint(self) -> str:
        return STATE_HINTS.get(self.state, "") if not self.ready else ""


def own_adb_dir() -> Path:
    return data_dir() / "platform-tools"


def find_adb(env: dict[str, str] | None = None) -> str | None:
    """Pixe11's own adb, then PATH, then the Android SDK; None when there is none."""
    env = os.environ if env is None else env
    own = own_adb_dir() / "adb.exe"
    if own.is_file():
        return str(own)
    on_path = shutil.which("adb", path=env.get("PATH"))
    if on_path:
        return on_path
    roots = [env.get("ANDROID_HOME"), env.get("ANDROID_SDK_ROOT")]
    if env.get("LOCALAPPDATA"):
        roots.append(str(Path(env["LOCALAPPDATA"]) / "Android" / "Sdk"))
    for root in roots:
        if root and (Path(root) / "platform-tools" / "adb.exe").is_file():
            return str(Path(root) / "platform-tools" / "adb.exe")
    return None


def parse_devices(text: str) -> list[tuple[str, str, str]]:
    """`adb devices -l` output -> [(serial, state, model)]; model is "" when adb gives none."""
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*", "adb ")):
            continue
        # "<serial> <state> key:value ...", where the state may be two words ("no permissions ...")
        m = re.match(r"(\S+)\s+(no permissions|\S+)(.*)", line)
        if m is None:
            continue
        serial, state, rest = m.groups()
        model = re.search(r"\bmodel:(\S+)", rest)
        found.append((serial, state, model.group(1).replace("_", " ") if model else ""))
    return found


def parse_forwards(text: str, remote_port: int = PHONE_PORT) -> dict[str, int]:
    """`adb forward --list` -> {serial: local port} for forwards to the phone's `remote_port`."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == f"tcp:{remote_port}" and parts[1].startswith("tcp:"):
            port = parts[1][4:]
            if port.isdigit():
                out[parts[0]] = int(port)
    return out


def serial_of(address: str) -> str | None:
    """The serial in a "usb:<serial>" address, else None."""
    text = address.strip()
    return text[len(ADDRESS_PREFIX):] or None if text.startswith(ADDRESS_PREFIX) else None


class AdbError(RuntimeError):
    pass


class Adb:
    """Runs adb commands without a console window (the packaged app is a windowed exe)."""

    def __init__(self, path: str) -> None:
        self.path = path

    def run(self, *args: str, timeout: float = ADB_TIMEOUT_S) -> str:
        try:  # cwd: the adb server outlives Pixe11 and would otherwise sit in (and lock) the app folder
            r = subprocess.run([self.path, *args], capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, encoding="utf-8",
                               errors="replace", cwd=tempfile.gettempdir())
        except (OSError, subprocess.TimeoutExpired) as e:
            raise AdbError(f"adb {' '.join(args)}: {e}") from e
        if r.returncode != 0:
            raise AdbError(f"adb {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
        return r.stdout

    def devices(self) -> list[tuple[str, str, str]]:
        return parse_devices(self.run("devices", "-l"))

    def forwards(self) -> dict[str, int]:
        return parse_forwards(self.run("forward", "--list"))

    def forward(self, serial: str, local_port: int = 0) -> int:
        """Forwards local `local_port` (0: adb picks a free one) to the phone's 4747; returns the local port."""
        out = self.run("-s", serial, "forward", f"tcp:{local_port}", f"tcp:{PHONE_PORT}").strip()
        if local_port:
            return local_port
        if not out.isdigit():
            raise AdbError(f"adb forward gave no port: {out!r}")
        return int(out)

    def remove_forward(self, local_port: int) -> None:
        self.run("forward", "--remove", f"tcp:{local_port}")


class UsbWatcher:
    """Polls adb every POLL_S while enabled; calls `on_change(phones)` from its thread when the list changes.

    `adb_factory()` returns an Adb or None (no adb found); it is asked again on every poll, so an adb
    installed or downloaded while Pixe11 runs is picked up. `on_change` gets [] when adb is missing;
    `adb_missing` tells the two apart."""

    def __init__(self, on_change: Callable[[list[UsbPhone]], None],
                 adb_factory: Callable[[], Adb | None] | None = None, poll_s: float = POLL_S) -> None:
        self._on_change = on_change
        self._adb_factory = adb_factory or (lambda: (lambda p: Adb(p) if p else None)(find_adb()))
        self._poll_s = poll_s
        self._ports: dict[str, int] = {}   # serial -> local port, kept for the session
        self._last: list[UsbPhone] | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._enabled = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.adb_missing = False

    def start(self) -> None:
        if self._thread is None and ENABLED:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="pixe11-usb", daemon=True)
            self._thread.start()

    def set_enabled(self, enabled: bool) -> None:
        """Polls only while enabled (the phone page is shown and nothing streams); forwards stay."""
        if enabled:
            self._enabled.set()
            self._wake.set()
        else:
            self._enabled.clear()

    def poll_now(self) -> None:
        self._wake.set()

    def port_for(self, serial: str) -> int | None:
        with self._lock:
            return self._ports.get(serial)

    def ensure_forward(self, serial: str) -> int | None:
        """Forwards now (used when connecting); returns the local port or None."""
        adb = self._adb_factory()
        if adb is None:
            return None
        try:
            return self._forward(adb, serial, adb.forwards())
        except AdbError as e:
            log.info("%s", e)
            return None

    def stop(self) -> None:
        """Stops polling and removes the forwards this watcher made."""
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=ADB_TIMEOUT_S + 1)
        with self._lock:
            ports, self._ports = list(self._ports.values()), {}
        adb = self._adb_factory() if ports else None
        for port in ports:
            try:
                adb and adb.remove_forward(port)
            except AdbError:
                pass

    # internals ------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._enabled.is_set():
                try:
                    self._poll()
                except Exception:
                    log.exception("USB poll failed")
            self._wake.wait(self._poll_s)
            self._wake.clear()

    def _forward(self, adb: Adb, serial: str, existing: dict[str, int]) -> int:
        with self._lock:
            want = self._ports.get(serial)
        if want is not None and existing.get(serial) == want:
            return want
        if want is None and serial in existing:
            port = existing[serial]
        else:
            port = adb.forward(serial, want or 0)
        with self._lock:
            self._ports[serial] = port
        return port

    def _poll(self) -> None:
        adb = self._adb_factory()
        self.adb_missing = adb is None
        phones: list[UsbPhone] = []
        if adb is not None:
            try:
                devices = adb.devices()
                existing = adb.forwards() if any(s == "device" for _, s, _ in devices) else {}
                for serial, state, model in devices:
                    port = None
                    if state == "device":
                        try:
                            port = self._forward(adb, serial, existing)
                        except AdbError as e:
                            log.info("%s", e)
                    phones.append(UsbPhone(serial, model or serial, state, port))
            except AdbError as e:
                log.info("%s", e)
        if phones != self._last:
            self._last = phones
            try:
                self._on_change(phones)
            except Exception:
                log.exception("on_change callback failed")


def download_adb(opener=urllib.request.urlopen, timeout: float = 60.0) -> Path:
    """Fetches Google's platform-tools zip and keeps adb (and its DLLs) in Pixe11's data folder.

    Returns the adb.exe path. Raises OSError (offline, HTTP error) or ValueError (not the expected zip)."""
    req = urllib.request.Request(PLATFORM_TOOLS_URL, headers={"User-Agent": "Pixe11"})
    with opener(req, timeout=timeout) as resp:
        data = resp.read()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValueError("the platform-tools download is not a zip") from e
    names = {Path(n).name: n for n in zf.namelist() if n.startswith("platform-tools/") and not n.endswith("/")}
    if "adb.exe" not in names:
        raise ValueError("the platform-tools download has no adb.exe")
    dest = own_adb_dir()
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for name in ADB_FILES:
        if name in names:
            (tmp / name).write_bytes(zf.read(names[name]))
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return dest / "adb.exe"
