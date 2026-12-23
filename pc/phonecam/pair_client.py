"""The PC's end of pairing: the conversation with the phone, by QR code or by comparing 6 digits.

pair_qr() and pair_digits() block; run them on a thread of their own, which then also owns the TLS socket. They save
nothing: the caller stores the Paired that they return, and connects again with its token.

The user may start here before "Pair a PC" is open on the phone, so a phone that says "closed" is asked again until the
time is over. Nothing secret is sent by that.
"""

import collections
import hmac
import json
import logging
import secrets
import select
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import net, pairing, secure
from .protocol import FrameReader, MsgType, ProtocolError, encode_json

log = logging.getLogger("phonecam.pair_client")

WINDOW_S = 120.0  # how long the phone keeps its pairing open, and how long a QR secret is good
RETRY_S = 1.0
POLL_S = 0.1  # how often a waiting conversation looks at `cancel` and `confirmed`
ANSWER_S = 5.0  # for a step that needs nobody to do anything
MAX_NAME = 60  # the phone takes at most 1024 bytes for a message
TOKEN_LEN = 32
_RETRY = ("closed", "busy")
_PHONE_REASONS = ("closed", "busy", "wrong", "cancelled", "timeout", "full")


@dataclass(frozen=True)
class Paired:
    f: bytes  # SHA-256 of the phone's certificate
    name: str  # as the phone gave it: clean it before showing or storing
    token: bytes

    def __repr__(self) -> str:  # the token must not reach a log
        return f"Paired({self.f.hex()[:8]}, {self.name!r})"


class PairError(Exception):
    """No pairing, and nothing to save. `reason`: "stopped" (`cancel` was set), "cancelled" or "full" (by the phone),
    "wrong" (a check failed: maybe somebody is in the middle), "timeout" or "lost" (the connection ended)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def pair_qr(host: str, port: int, secret: bytes, pc_name: str, cancel: threading.Event,
            *, window: float = WINDOW_S) -> Paired:
    """Pairs with the phone that scans the QR code with `secret`. Use a secret once, and only for `window` seconds."""

    def steps(talk: _Talk) -> str:
        np = secrets.token_bytes(pairing.HASH_LEN)
        talk.say(step="start", how="qr", name=_wire_name(pc_name), np=np.hex())
        msg = talk.expect("nonce", ANSWER_S)
        nh, name = _hex(msg, "nh", pairing.HASH_LEN), _name(msg)
        talk.begun = True
        talk.say(step="proof", mac=pairing.proof(secret, "pc", talk.f, np, nh).hex())
        theirs = _hex(talk.expect("proof"), "mac", pairing.HASH_LEN)  # it comes when the user has scanned
        if not hmac.compare_digest(theirs, pairing.proof(secret, "phone", talk.f, np, nh)):
            raise PairError("wrong")
        return name

    return _pair(host, port, cancel, window, steps)


def pair_digits(host: str, port: int, pc_name: str, show: Callable[[str, str], None], confirmed: threading.Event,
                cancel: threading.Event, *, window: float = WINDOW_S) -> Paired:
    """Pairs by numbers: calls `show(digits, phone_name)` once, on this thread, then waits for `confirmed`, which the
    user sets when the phone shows the same digits."""

    def steps(talk: _Talk) -> str:
        talk.say(step="start", how="digits", name=_wire_name(pc_name))
        commit = _hex(talk.expect("commit", ANSWER_S), "commit", pairing.HASH_LEN)
        talk.begun = True
        np = secrets.token_bytes(pairing.HASH_LEN)
        talk.say(step="nonce", np=np.hex())
        msg = talk.expect("nonce", ANSWER_S)
        nh, name = _hex(msg, "nh", pairing.HASH_LEN), _name(msg)
        if not hmac.compare_digest(commit, pairing.commit(nh)):
            raise PairError("wrong")
        show(pairing.digits(talk.f, np, nh), name)
        talk.wait_for(confirmed)
        return name

    return _pair(host, port, cancel, window, steps)


def _pair(host: str, port: int, cancel: threading.Event, window: float,
          steps: Callable[["_Talk"], str]) -> Paired:
    deadline = time.monotonic() + window
    while True:
        try:
            return _attempt(host, port, cancel, deadline, steps)
        except _Again as e:
            log.debug("asking the phone again: %s", e)
        if cancel.wait(min(RETRY_S, max(0.0, deadline - time.monotonic()))):
            raise PairError("stopped")
        if time.monotonic() >= deadline:
            raise PairError("timeout")


class _Again(Exception):
    """The phone is not ready, and the pairing has not begun."""


def _attempt(host: str, port: int, cancel: threading.Event, deadline: float,
             steps: Callable[["_Talk"], str]) -> Paired:
    talk = None

    def over() -> bool:
        return cancel.is_set() or time.monotonic() >= deadline

    try:
        tls, f = secure.wrap(net.connect(host, port, over), stopped=over)
        talk = _Talk(tls, f, cancel, deadline)
        name = steps(talk)
        talk.say(step="ok")
        token = _hex(talk.expect("token"), "token", TOKEN_LEN)
        # The phone keeps the pairing only when its token went out on a connection that still stands, so closing now
        # could leave us with a token that it has just dropped. AUTH_OK says that it is saved there.
        talk.expect_auth_ok()
        log.info("paired with %s", f.hex()[:8])
        return Paired(f, name, token)
    except PairError as e:
        if talk is not None and not talk.phone_ended:
            talk.say_fail({"stopped": "cancelled"}.get(e.reason, e.reason))
        if e.reason in _RETRY:
            raise _Again(e.reason) from None  # also from a phone that has let another PC in before us
        raise
    except (OSError, ProtocolError) as e:
        if cancel.is_set():
            raise PairError("stopped") from None
        if talk is not None and talk.begun:
            log.info("the connection ended while pairing: %s", e)
            raise PairError("lost") from None
        raise _Again(str(e)) from None
    finally:
        if talk is not None:
            talk.close()


class _Talk:
    """One connection that pairs. Everything runs on the caller's thread."""

    def __init__(self, tls: ssl.SSLSocket, f: bytes, cancel: threading.Event, deadline: float) -> None:
        self.f = f
        self.begun = False  # the phone has taken us on: from here a lost connection ends the pairing
        self.phone_ended = False
        self._tls = tls
        self._cancel = cancel
        self._deadline = deadline
        self._reader = FrameReader()
        self._inbox: collections.deque[tuple[MsgType, bytes]] = collections.deque()

    def close(self) -> None:
        self._tls.close()

    def say(self, **step: str) -> None:
        self._send(encode_json(MsgType.PAIR, step), self._deadline)

    def say_fail(self, reason: str) -> None:
        """Best effort, also after `cancel`."""
        if reason not in _PHONE_REASONS:
            return
        try:
            self._send(encode_json(MsgType.PAIR, {"step": "fail", "reason": reason}), time.monotonic() + 0.5, last=True)
        except (OSError, PairError):
            pass

    def expect(self, step: str, seconds: float | None = None) -> dict:
        """The phone's next message, which must be this step."""
        msg_type, payload = self._next(seconds)
        if msg_type != MsgType.PAIR:
            raise PairError("wrong")
        msg = _json(payload)
        if msg.get("step") == "fail":
            self._failed(msg)
        if msg.get("step") != step:
            raise PairError("wrong")
        return msg

    def expect_auth_ok(self) -> None:
        msg_type, payload = self._next(ANSWER_S)
        if msg_type == MsgType.PAIR and _json(payload).get("step") == "fail":
            self._failed(_json(payload))
        if msg_type != MsgType.AUTH_OK:
            raise PairError("wrong")

    def wait_for(self, confirmed: threading.Event) -> None:
        """Until the user confirms here. The phone may only give up meanwhile."""
        while not confirmed.is_set():
            self._check()
            if self._inbox or self._receive(POLL_S):
                msg_type, payload = self._inbox.popleft()
                if msg_type == MsgType.PAIR and _json(payload).get("step") == "fail":
                    self._failed(_json(payload))
                raise PairError("wrong")

    def _failed(self, msg: dict) -> None:
        self.phone_ended = True
        reason = msg.get("reason")
        raise PairError(reason if reason in _PHONE_REASONS else "cancelled")

    def _check(self) -> None:
        if self._cancel.is_set():
            raise PairError("stopped")
        if time.monotonic() >= self._deadline:
            raise PairError("timeout")

    def _next(self, seconds: float | None) -> tuple[MsgType, bytes]:
        end = self._deadline if seconds is None else time.monotonic() + seconds
        while not self._inbox:
            self._check()
            if time.monotonic() >= end:
                raise ConnectionError("the phone does not answer")
            self._receive(min(POLL_S, max(0.0, end - time.monotonic())))
        return self._inbox.popleft()

    def _receive(self, seconds: float) -> bool:
        """Reads what is there, or waits up to `seconds` for it. True: a message is in the inbox."""
        try:
            data = self._tls.recv(net.RECV_SIZE)
        except ssl.SSLWantReadError:
            select.select([self._tls], [], [], seconds)
            return False
        except ssl.SSLWantWriteError:
            select.select([], [self._tls], [], seconds)
            return False
        if not data:
            raise ConnectionError("the phone closed the connection")
        self._inbox.extend(self._reader.feed(data))
        return bool(self._inbox)

    def _send(self, data: bytes, deadline: float, last: bool = False) -> None:
        view = memoryview(data)
        while view:
            if not last:
                self._check()
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("the phone does not read")
            try:
                view = view[self._tls.send(view):]
            except ssl.SSLWantWriteError:
                select.select([], [self._tls], [], min(POLL_S, left))
            except ssl.SSLWantReadError:
                select.select([self._tls], [], [], min(POLL_S, left))


def _json(payload: bytes) -> dict:
    try:
        msg = json.loads(payload)
    except (ValueError, RecursionError):
        msg = None
    if not isinstance(msg, dict):
        raise PairError("wrong")
    return msg


def _hex(msg: dict, key: str, length: int) -> bytes:
    value = msg.get(key)
    try:
        data = bytes.fromhex(value) if isinstance(value, str) else b""
    except ValueError:
        data = b""
    if len(data) != length:
        raise PairError("wrong")
    return data


def _name(msg: dict) -> str:
    name = msg.get("name")
    return name if isinstance(name, str) else ""


def _wire_name(name: str) -> str:
    return name[:MAX_NAME].encode("utf-8", "replace").decode("utf-8")
