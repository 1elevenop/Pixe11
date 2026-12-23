"""PhoneClient: TCP client for the phone stream (auth, reader thread, reconnect with backoff).

Listener callbacks run on the client's reader thread; listeners own any thread handoff.
"""

import errno
import json
import logging
import math
import select
import socket
import threading
import time
from typing import Literal, Protocol

from .protocol import (
    AudioPacket,
    FrameReader,
    MsgType,
    ProtocolError,
    VideoPacket,
    encode_json,
    unpack_audio,
    unpack_video,
)

log = logging.getLogger("phonecam.net")

State = Literal["connecting", "streaming", "reconnecting", "auth_failed", "rate_limited", "stopped"]

CONNECT_TIMEOUT = 5.0
IDLE_TIMEOUT = 3.0
BACKOFF = (1.0, 2.0, 4.0, 8.0, 10.0)  # last value repeats
RECV_SIZE = 65536
POLL_S = 0.1  # how often a connect attempt checks for stop()
_IN_PROGRESS = {0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, 10035}  # 10035: WSAEWOULDBLOCK


class ClientListener(Protocol):
    def on_state(self, state: State) -> None: ...
    def on_hello(self, msg: dict) -> None: ...
    def on_config(self, msg: dict) -> None: ...
    def on_video(self, pkt: VideoPacket) -> None: ...
    def on_audio(self, pkt: AudioPacket) -> None: ...
    def on_status(self, msg: dict) -> None: ...
    # Optional: def on_session(self) -> None, when the phone accepted the code: a new session starts, also after an
    # automatic reconnect; called before any of its messages.
    # Optional: def on_auth_fail(self, reason: str, retry_after_s: int | None, retrying: bool) -> None,
    # called just before the "auth_failed" / "rate_limited" state, or before "reconnecting" when a
    # lockout is waited out automatically (retrying=True).


class _AuthFailed(Exception):
    def __init__(self, reason: str, retry_after_s: int | None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after_s = retry_after_s


def _retry_seconds(value: object) -> int | None:
    """The phone's "retry_after_s" as 1..3600 whole seconds; None when it is not a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):  # an int is always finite
        return None
    return int(min(max(value, 1), 3600))  # clamp first: a huge int cannot become a float


def _auth_fail_info(payload: bytes) -> tuple[str, int | None]:
    """AUTH_FAIL payload -> (reason, retry_after_s); tolerant of junk (then "bad_code")."""
    try:
        msg = json.loads(payload)
    except ValueError:
        return "bad_code", None
    if not isinstance(msg, dict):
        return "bad_code", None
    reason = msg.get("reason")
    return reason if isinstance(reason, str) else "bad_code", _retry_seconds(msg.get("retry_after_s"))


class PhoneClient:
    def __init__(self, host: str, port: int, code: str, listener: ClientListener) -> None:
        self._host = host
        self._port = port
        self._code = code
        self._listener = listener
        self._state: State = "stopped"
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._attempt = 0
        self._authed_once = False  # the code was accepted at least once in this client's life

    @property
    def state(self) -> State:
        return self._state

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._set_state("connecting")
        self._thread = threading.Thread(target=self._run, name="phonecam-client", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_socket()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=CONNECT_TIMEOUT + 1.0)
        self._thread = None
        self._set_state("stopped")

    def send_control(self, cmd: dict) -> bool:
        """Send a CONTROL message; returns False (dropped) unless streaming."""
        sock = self._sock
        if self._state != "streaming" or sock is None:
            return False
        try:
            data = encode_json(MsgType.CONTROL, cmd)
            with self._send_lock:
                sock.sendall(data)
            return True
        except (OSError, ProtocolError) as e:
            log.warning("send_control failed: %s", e)
            return False

    # -- internals -------------------------------------------------------

    def _set_state(self, state: State) -> None:
        if self._stop.is_set() and state != "stopped":
            return  # stop() was called: nothing but the final "stopped" reaches the listener
        with self._state_lock:
            if self._state == state:
                return
            self._state = state
        self._call("on_state", state)

    def _call(self, name: str, *args, **kwargs) -> None:
        if self._stop.is_set() and name != "on_state":
            return  # no late hello/config/media/status after stop()
        try:
            getattr(self._listener, name)(*args, **kwargs)
        except Exception:
            log.exception("listener.%s raised", name)

    def _close_socket(self) -> None:
        sock, self._sock = self._sock, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _run(self) -> None:
        self._attempt = 0
        while not self._stop.is_set():
            try:
                self._session()
            except _AuthFailed as e:
                log.warning("authentication rejected by phone: %s", e.reason)
                # A lockout met while reconnecting with a code the phone already accepted (someone
                # else typed wrong codes) is waited out: the code is still right. Otherwise retrying
                # would not help (wrong code, or locked before ever pairing), so the client stops.
                retrying = e.reason == "rate_limited" and self._authed_once
                if hasattr(self._listener, "on_auth_fail"):
                    self._call("on_auth_fail", e.reason, e.retry_after_s, retrying=retrying)
                if not retrying:
                    self._set_state("rate_limited" if e.reason == "rate_limited" else "auth_failed")
                    return
                self._close_socket()
                self._set_state("reconnecting")
                if self._stop.wait(max(1.0, float(e.retry_after_s or BACKOFF[-1]))):
                    return
                continue
            except (OSError, ProtocolError, ValueError) as e:
                log.info("connection lost: %s", e)
            except Exception:  # whatever the phone sent, the client thread must live on to reconnect
                log.exception("connection dropped after an unexpected error")
            finally:
                self._close_socket()
            if self._stop.is_set():
                return
            self._set_state("reconnecting")
            delay = BACKOFF[min(self._attempt, len(BACKOFF) - 1)]
            self._attempt += 1
            if self._stop.wait(delay):
                return

    def _connect(self) -> socket.socket:
        """Like socket.create_connection with CONNECT_TIMEOUT, but stop() interrupts it within
        POLL_S (a blocking connect cannot be interrupted, which froze Disconnect for seconds)."""
        deadline = time.monotonic() + CONNECT_TIMEOUT
        error: OSError | None = None
        for family, type_, proto, _, addr in socket.getaddrinfo(self._host, self._port, type=socket.SOCK_STREAM):
            sock = socket.socket(family, type_, proto)
            self._sock = sock  # stop() closes it
            try:
                sock.setblocking(False)
                rc = sock.connect_ex(addr)
                if rc not in _IN_PROGRESS:
                    raise OSError(rc, f"connect failed ({rc})")
                while True:
                    if self._stop.is_set():
                        raise ConnectionError("stopped")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("connect timed out")
                    _, writable, failed = select.select([], [sock], [sock], min(POLL_S, remaining))
                    if writable or failed:
                        err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        if err:
                            raise OSError(err, f"connect failed ({err})")
                        break
                sock.setblocking(True)
                return sock
            except OSError as e:
                error = e
                self._close_socket()
                if self._stop.is_set():
                    break
        raise error or OSError(f"cannot resolve {self._host}")

    def _session(self) -> None:
        sock = self._connect()
        if self._stop.is_set():
            return
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(IDLE_TIMEOUT)
        with self._send_lock:
            sock.sendall(
                encode_json(MsgType.AUTH, {"code": self._code, "client": "phonecam-pc", "version": 1})
            )
        reader = FrameReader()
        authed = False
        while not self._stop.is_set():
            try:
                data = sock.recv(RECV_SIZE)
            except socket.timeout:
                raise ConnectionError(f"no data for {IDLE_TIMEOUT:g}s") from None
            if not data:
                raise ConnectionError("peer closed")
            for msg_type, payload in reader.feed(data):
                if msg_type == MsgType.AUTH_FAIL:
                    raise _AuthFailed(*_auth_fail_info(payload))
                if msg_type == MsgType.AUTH_OK:
                    authed = True
                    self._authed_once = True
                    self._attempt = 0
                    if hasattr(self._listener, "on_session"):
                        self._call("on_session")
                    self._set_state("streaming")
                    continue
                if not authed:
                    continue
                self._dispatch(msg_type, payload)

    def _dispatch(self, msg_type: MsgType, payload: bytes) -> None:
        if msg_type == MsgType.VIDEO:
            self._call("on_video", unpack_video(payload))
        elif msg_type == MsgType.AUDIO:
            self._call("on_audio", unpack_audio(payload))
        elif msg_type in (MsgType.HELLO, MsgType.CONFIG, MsgType.STATUS):
            name = {MsgType.HELLO: "on_hello", MsgType.CONFIG: "on_config", MsgType.STATUS: "on_status"}[msg_type]
            self._call(name, json.loads(payload))
