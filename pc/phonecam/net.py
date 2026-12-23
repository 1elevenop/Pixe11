"""PhoneClient: the PC's end of the phone stream (TLS or the old protocol, auth, reconnect with backoff).

One thread does everything with the socket: connect, handshake, read, write and close. An SSLSocket used by two
threads fails and can damage its records, and closing it while another thread sends can put plain bytes on the wire. So
send_control() only queues, and stop() only sets a flag; both wake the thread.

Listener callbacks run on that thread; listeners own any thread handoff.

Which protocol: always TLS first. See PhoneClient._open for how an old phone is told from a dropped link.
"""

import collections
import errno
import json
import logging
import math
import select
import socket
import ssl
import threading
import time
from collections.abc import Callable
from typing import Literal, Protocol

from . import secure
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

State = Literal["connecting", "streaming", "reconnecting", "auth_failed", "rate_limited", "not_paired",
                "update_needed", "stopped"]

CONNECT_TIMEOUT = 5.0
IDLE_TIMEOUT = 3.0
BACKOFF = (1.0, 2.0, 4.0, 8.0, 10.0)  # last value repeats
RECV_SIZE = 65536
QUEUE_MAX = 256  # commands waiting to be sent; more only pile up when the phone has stopped reading
TURN = 16  # sends, then reads, before the other side of the loop gets its turn
QUIET_S = 0.3  # how long the second try waits before its hello, see PhoneClient._open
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
    # called just before the "auth_failed" / "rate_limited" / "not_paired" / "update_needed" state, or before
    # "reconnecting" when a lockout is waited out automatically (retrying=True).


# AUTH_FAIL reasons that are a state of their own; any other is "auth_failed"
_REFUSED_STATES = ("rate_limited", "not_paired", "update_needed")


class _AuthFailed(Exception):
    """Not accepted: by the phone (AUTH_FAIL), or by us (its certificate is unknown, or it is too old)."""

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


class _Outbox:
    """What one session still has to send, and the socket pair that wakes its thread out of select()."""

    def __init__(self, first: bytes) -> None:
        self._lock = threading.Lock()
        self._queue = collections.deque([first])
        self._closed = False
        self.wake_socket, self._wake = socket.socketpair()
        self.wake_socket.setblocking(False)
        self._wake.setblocking(False)

    def put(self, data: bytes) -> bool:
        """False when the queue is full or the session is over."""
        with self._lock:
            if self._closed or len(self._queue) >= QUEUE_MAX:
                return False
            self._queue.append(data)
            self._signal()
            return True

    def take(self) -> bytes | None:
        with self._lock:
            return self._queue.popleft() if self._queue else None

    def wake(self) -> None:
        with self._lock:
            if not self._closed:
                self._signal()

    def _signal(self) -> None:
        try:
            self._wake.send(b"x")
        except OSError:
            pass  # full: it is awake already

    def drain(self) -> None:
        """After select() and before take(): a put() after this wakes the thread again."""
        try:
            while self.wake_socket.recv(4096):
                pass
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._queue.clear()
            self.wake_socket.close()
            self._wake.close()


def connect(host: str, port: int, stopped: Callable[[], bool]) -> socket.socket:
    """Like socket.create_connection with CONNECT_TIMEOUT, but it looks at `stopped` every POLL_S (a blocking connect
    cannot be interrupted, which froze Disconnect for seconds). The socket is non-blocking."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    error: OSError | None = None
    for family, type_, proto, _, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        sock = socket.socket(family, type_, proto)
        try:
            sock.setblocking(False)
            rc = sock.connect_ex(addr)
            if rc not in _IN_PROGRESS:
                raise OSError(rc, f"connect failed ({rc})")
            while True:
                if stopped():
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
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return sock
        except OSError as e:
            error = e
            sock.close()
            if stopped():
                break
    raise error or OSError(f"cannot resolve {host}")


class PhoneClient:
    """`token_for(F)` gives the token for the phone whose certificate has the SHA-256 `F`, or None: not paired. It runs
    on the client's thread, for every connection.

    `allow_old` permits the old, unencrypted protocol with `code`. It never applies when `paired` is set (the caller
    knows this address or name as a paired phone), nor after TLS has worked once in this client's life."""

    def __init__(self, host: str, port: int, listener: ClientListener, *,
                 token_for: Callable[[bytes], bytes | None], code: str = "", allow_old: bool = False,
                 paired: bool = False) -> None:
        self._host = host
        self._port = port
        self._listener = listener
        self._token_for = token_for
        self._code = code
        self._old_allowed = allow_old and not paired
        self._state: State = "stopped"
        self._state_lock = threading.Lock()
        self._stop = threading.Event()  # of the latest start(); each thread keeps its own, so none comes back to life
        self._thread: threading.Thread | None = None
        self._outbox: _Outbox | None = None
        self.phone_f: bytes | None = None  # F of the phone at the last connection; None: old protocol, or none yet
        self._attempt = 0
        self._authed_once = False  # the phone accepted this client at least once in its life
        self._tls_worked = False  # a handshake was completed: from now on only TLS
        self._old_worked = False  # the phone accepted the code in the old protocol: go straight to it

    @property
    def state(self) -> State:
        return self._state

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = stop = threading.Event()
        self._set_state("connecting", stop)
        self._thread = threading.Thread(target=self._run, args=(stop,), name="phonecam-client", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        outbox = self._outbox
        if outbox is not None:
            outbox.wake()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=CONNECT_TIMEOUT + 1.0)
        self._thread = None
        self._set_state("stopped", self._stop)

    def send_control(self, cmd: dict) -> bool:
        """Queue a CONTROL message; True means queued, not received. False (dropped) unless streaming, or when the
        phone has stopped reading and the queue is full. Never blocks."""
        outbox = self._outbox  # before the state: an old session's outbox is closed, a new one's not yet streaming
        if self._state != "streaming" or outbox is None:
            return False
        try:
            data = encode_json(MsgType.CONTROL, cmd)
        except ProtocolError as e:
            log.warning("send_control failed: %s", e)
            return False
        return outbox.put(data)

    # -- internals: all on the client's thread ---------------------------

    def _set_state(self, state: State, stop: threading.Event) -> None:
        with self._state_lock:
            if stop.is_set() and state != "stopped":
                return  # stop() was called: nothing but the final "stopped" reaches the listener
            if self._state == state:
                return
            self._state = state
        self._call("on_state", state)

    def _call(self, name: str, *args, **kwargs) -> None:
        try:
            getattr(self._listener, name)(*args, **kwargs)
        except Exception:
            log.exception("listener.%s raised", name)

    def _run(self, stop: threading.Event) -> None:
        self._attempt = 0
        while not stop.is_set():
            try:
                self._session(stop)
            except _AuthFailed as e:
                if stop.is_set():
                    return
                log.warning("not accepted: %s", e.reason)
                # A lockout met while reconnecting with a code the phone already accepted (someone
                # else typed wrong codes) is waited out: the code is still right. Otherwise retrying
                # would not help (wrong code, or locked before ever pairing), so the client stops.
                retrying = e.reason == "rate_limited" and self._authed_once
                if hasattr(self._listener, "on_auth_fail"):
                    self._call("on_auth_fail", e.reason, e.retry_after_s, retrying=retrying)
                if not retrying:
                    self._set_state(e.reason if e.reason in _REFUSED_STATES else "auth_failed", stop)
                    return
                self._set_state("reconnecting", stop)
                if stop.wait(max(1.0, float(e.retry_after_s or BACKOFF[-1]))):
                    return
                continue
            except (OSError, ProtocolError, ValueError) as e:
                log.info("connection lost: %s", e)
            except Exception:  # whatever the phone sent, the client thread must live on to reconnect
                log.exception("connection dropped after an unexpected error")
            if stop.is_set():
                return
            self._set_state("reconnecting", stop)
            delay = BACKOFF[min(self._attempt, len(BACKOFF) - 1)]
            self._attempt += 1
            if stop.wait(delay):
                return

    def _connect(self, stop: threading.Event) -> socket.socket:
        return connect(self._host, self._port, stop.is_set)

    def _open(self, stop: threading.Event) -> tuple[ssl.SSLSocket, bytes] | None:
        """Connects with TLS: the socket and F. None: the phone is there, but it is an old one.

        A phone with Pixe11 0.5 closes the connection when it gets our TLS hello. One such close proves little: a
        Wi-Fi hiccup, a phone that has too many connections, and adb's port forward while Pixe11 is not started on
        the phone all look the same. So the first close leads at once to a second try, which stays quiet for QUIET_S
        before its hello. Closed while we are quiet: nobody is there for us, a dropped link. Kept open, and closed
        again on the hello: an old phone. A timeout or a refused connection never counts, and neither does anything
        after the first TLS byte from the phone."""
        for quiet in (0.0, QUIET_S):
            sock = self._connect(stop)
            if quiet:
                self._stay_quiet(sock, quiet, stop)
            try:
                tls = secure.wrap(sock, timeout=CONNECT_TIMEOUT, stopped=stop.is_set)
            except secure.NotTls as e:
                if self._tls_worked:
                    raise  # it spoke TLS before, so this is no old phone: a dropped link
                log.info("%s", e)
                continue
            self._tls_worked = True
            return tls
        return None

    @staticmethod
    def _stay_quiet(sock: socket.socket, seconds: float, stop: threading.Event) -> None:
        """Raises (and closes `sock`) when the peer closes the connection though we sent nothing."""
        deadline = time.monotonic() + seconds
        try:
            while (left := deadline - time.monotonic()) > 0:
                if stop.is_set():
                    raise ConnectionError("stopped")
                if select.select([sock], [], [], min(POLL_S, left))[0]:
                    if not sock.recv(1, socket.MSG_PEEK):
                        raise ConnectionError("the peer closes before our hello")
                    return  # it speaks first: no Pixe11, the handshake will tell
        except BaseException:
            sock.close()
            raise

    def _session(self, stop: threading.Event) -> None:
        """One connection, from connect to close. Returns after stop(); every other end is an exception."""
        opened = None if self._old_worked else self._open(stop)
        if opened is not None:
            sock, f = opened
            self.phone_f = f
            try:
                token = self._token_for(f)
            except BaseException:
                sock.close()
                raise
            if token is None:
                sock.close()
                raise _AuthFailed("not_paired", None)
            auth = {"token": token.hex(), "client": "phonecam-pc", "version": 2}
        else:
            if not self._old_allowed:
                raise _AuthFailed("update_needed", None)
            sock = self._connect(stop)
            self.phone_f = None
            log.info("old protocol, not encrypted")
            auth = {"code": self._code, "client": "phonecam-pc", "version": 1}
        outbox = None
        try:
            if stop.is_set():
                return  # a new start() may already have published its own outbox
            self._outbox = outbox = _Outbox(encode_json(MsgType.AUTH, auth))
            self._pump(sock, outbox, stop, old=opened is None)
        finally:
            if outbox is not None:
                outbox.close()  # before the state changes: what is still queued belongs to this session
            sock.close()  # only close(): SSLSocket.shutdown() would end the encryption first

    def _pump(self, sock: socket.socket, outbox: _Outbox, stop: threading.Event, old: bool) -> None:
        """Sends the outbox and dispatches what comes, until stop() (returns) or the end of the session (raises). `sock`
        is a TLS socket or, in the old protocol, a plain one: only the exceptions for "not now" differ."""
        reader = FrameReader()
        authed = False
        unsent: memoryview | None = None  # TLS wants a write that did not fit repeated with the same bytes
        last = time.monotonic()
        while not stop.is_set():
            want_write = False
            for _ in range(TURN):
                if unsent is None:
                    data = outbox.take()
                    if data is None:
                        more = False
                        break
                    unsent = memoryview(data)
                try:
                    sent = sock.send(unsent)
                except (ssl.SSLWantWriteError, BlockingIOError):
                    want_write, more = True, False
                    break
                except ssl.SSLWantReadError:
                    more = False
                    break
                unsent = unsent[sent:] if sent < len(unsent) else None
            else:
                more = True
            # Until nothing is left: bytes that TLS has already decrypted do not show up in select().
            for _ in range(TURN):
                try:
                    data = sock.recv(RECV_SIZE)
                except (ssl.SSLWantReadError, BlockingIOError):
                    break
                except ssl.SSLWantWriteError:
                    want_write = True
                    break
                if not data:
                    raise ConnectionError("peer closed")
                for msg_type, payload in reader.feed(data):
                    if stop.is_set():
                        return  # no late hello/config/media/status after stop()
                    if msg_type == MsgType.AUTH_FAIL:
                        self._refused(payload, old)
                    elif msg_type == MsgType.AUTH_OK:
                        authed = True
                        self._accepted(old, stop)
                    elif authed:
                        self._dispatch(msg_type, payload)
                last = time.monotonic()  # after the callbacks: a slow one is not the phone's silence
            else:
                more = True
            left = last + IDLE_TIMEOUT - time.monotonic()
            if left <= 0:
                raise ConnectionError(f"no data for {IDLE_TIMEOUT:g}s")
            readable, _, _ = select.select([sock, outbox.wake_socket], [sock] if want_write else [], [],
                                           0 if more else left)
            if outbox.wake_socket in readable:
                outbox.drain()

    def _accepted(self, old: bool, stop: threading.Event) -> None:
        self._authed_once = True
        self._old_worked = old
        self._attempt = 0
        if hasattr(self._listener, "on_session"):
            self._call("on_session")
        self._set_state("streaming", stop)

    def _refused(self, payload: bytes, old: bool) -> None:
        """AUTH_FAIL: the connection is over, however it ends (a phone may leave out TLS's goodbye)."""
        reason, retry_after_s = _auth_fail_info(payload)
        if reason == "update_needed" and old and self._old_worked:
            self._old_worked = False
            raise ConnectionError("the phone was updated and wants TLS now")
        raise _AuthFailed(reason, retry_after_s)

    def _dispatch(self, msg_type: MsgType, payload: bytes) -> None:
        if msg_type == MsgType.VIDEO:
            self._call("on_video", unpack_video(payload))
        elif msg_type == MsgType.AUDIO:
            self._call("on_audio", unpack_audio(payload))
        elif msg_type in (MsgType.HELLO, MsgType.CONFIG, MsgType.STATUS):
            name = {MsgType.HELLO: "on_hello", MsgType.CONFIG: "on_config", MsgType.STATUS: "on_status"}[msg_type]
            self._call(name, json.loads(payload))
