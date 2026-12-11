"""One Pixe11 per user: a second launch hands its arguments to the running one and exits.

The first instance listens on a local socket (a named pipe on Windows). A later launch connects,
sends a JSON message (`{"connect": ..., "code": ...}`, both optional) and quits; the running
window comes to the front (and out of the tray) and connects if asked.
"""
import getpass
import hashlib
import json
import logging
import sys
import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

TIMEOUT_MS = 3000  # a slow or busy machine can take over a second to answer
STARTUP_WAIT_S = 15  # how long a later launch waits for a starting one to listen


def server_name(settings_file: str | None = None) -> str:
    """Per user; a run with its own --settings file is a separate app (e.g. a dev copy)."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    name = f"Pixe11-{user}"
    if settings_file:
        name += "-" + hashlib.sha1(settings_file.lower().encode()).hexdigest()[:8]
    return name


def _allow_foreground() -> None:
    """Windows only lets the process that has the focus (this new one) give it away."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except Exception:
            pass


def hand_over(name: str, message: dict) -> bool:
    """Send `message` to a running instance. True if one took it (this launch should exit)."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(TIMEOUT_MS):
        return False
    _allow_foreground()
    sock.write(json.dumps(message).encode() + b"\n")
    sock.flush()
    if not sock.waitForBytesWritten(TIMEOUT_MS):
        log.warning("single instance: the running Pixe11 didn't take the message")
    # Close and wait until the pipe is really closed: this process exits right after, and an exit
    # while the message is still on its way loses it.
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.waitForDisconnected(TIMEOUT_MS)
    return True  # one is running either way: don't start a second


class Claim:
    """Held by the one instance from its first moment (before the slow start), so two launches a
    fraction of a second apart can't both start. A named mutex on Windows, a QLockFile elsewhere."""

    def __init__(self, name: str):
        self._handle = None
        self._lock = None
        self.owned = False
        if sys.platform == "win32":
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            self._handle = k32.CreateMutexW(None, False, "Local\\" + name)
            self.owned = bool(self._handle) and ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
        else:
            from PySide6.QtCore import QDir, QLockFile
            self._lock = QLockFile(QDir.temp().filePath(name + ".lock"))
            self._lock.setStaleLockTime(0)
            self.owned = self._lock.tryLock(0)


def acquire(name: str, message: dict) -> Claim | None:
    """The claim if this launch is the one instance; None if a running one took `message` (exit)."""
    if hand_over(name, message):
        return None
    claim = Claim(name)
    if claim.owned:
        return claim
    deadline = time.monotonic() + STARTUP_WAIT_S  # another launch is starting: wait for it to listen
    while time.monotonic() < deadline:
        if hand_over(name, message):
            return None
        time.sleep(0.2)
    return None  # still starting (or stuck): never a second copy


class InstanceServer(QObject):
    """Listens for later launches; emits each one's message."""

    message = Signal(dict)

    def __init__(self, name: str, parent: QObject | None = None):
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._accept)
        if not self._server.listen(name):
            QLocalServer.removeServer(name)  # left behind by a crashed instance
            if not self._server.listen(name):
                log.warning("single instance: can't listen on %s: %s", name, self._server.errorString())

    def _accept(self) -> None:
        while (sock := self._server.nextPendingConnection()) is not None:
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.bytesAvailable():
                self._read(sock)

    def _read(self, sock: QLocalSocket) -> None:
        if not sock.canReadLine():
            return
        try:
            msg = json.loads(bytes(sock.readLine()).decode())
        except ValueError:
            msg = {}
        self.message.emit(msg if isinstance(msg, dict) else {})
