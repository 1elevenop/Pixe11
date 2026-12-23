"""TLS to the phone. The phone's certificate is one it made for itself, so its names and dates mean nothing: the PC
knows a phone only by F, the SHA-256 of the certificate, and compares F before it sends anything secret."""

import hashlib
import logging
import select
import socket
import ssl
import time
from collections.abc import Callable

log = logging.getLogger("phonecam.secure")

HANDSHAKE_TIMEOUT = 5.0
POLL_S = 0.1  # how often a waiting handshake checks for a stop
# The first byte of a TLS record: handshake or alert, or one of the other two when do_handshake already took the first
_TLS_FIRST = (b"\x16", b"\x15", b"\x14", b"\x17")
_NOT_TLS_REASONS = ("WRONG_VERSION_NUMBER", "HTTP_REQUEST", "UNKNOWN_PROTOCOL")


class NotTls(ConnectionError):
    """The peer took the connection, but closed it on our hello or answered with something that is not TLS."""


def _context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # F takes the place of the usual checks, see wrap()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")  # for 1.2; the ones of 1.3 are all fine
    context.options |= ssl.OP_NO_TICKET | ssl.OP_NO_RENEGOTIATION  # and no session is ever passed on: no resumption
    return context


def wrap(sock: socket.socket, *, timeout: float = HANDSHAKE_TIMEOUT,
         stopped: Callable[[], bool] = lambda: False) -> tuple[ssl.SSLSocket, bytes]:
    """The TLS handshake over a connected socket: the TLS socket, non-blocking, and F. The caller must know F before it
    sends anything secret. Takes `sock` over: it is closed when this fails. Raises NotTls (maybe an old phone),
    TimeoutError, or another OSError, also when `stopped()` turns true.

    The TLS socket must be used by one thread only: SSLSocket has no lock of its own."""
    try:
        sock.setblocking(False)
        tls = _context().wrap_socket(sock, do_handshake_on_connect=False)
    except BaseException:
        sock.close()
        raise
    try:
        _handshake(tls, time.monotonic() + timeout, stopped)
        cert = tls.getpeercert(binary_form=True)
        if not cert:
            raise ConnectionError("the phone showed no certificate")
        log.info("%s %s", tls.version(), tls.cipher()[0])
        return tls, hashlib.sha256(cert).digest()
    except BaseException:
        tls.close()
        raise


def _handshake(tls: ssl.SSLSocket, deadline: float, stopped: Callable[[], bool]) -> None:
    spoke = False  # the peer's first byte came, and it was TLS: whatever happens now, this is no old phone
    while True:
        try:
            tls.do_handshake()
            return
        except ssl.SSLWantReadError:
            read, write = [tls], []
        except ssl.SSLWantWriteError:
            read, write = [], [tls]
        except OSError as e:
            if not spoke and _closed_or_not_tls(e):
                raise NotTls(f"no TLS: {e}") from None
            raise
        while True:
            if stopped():
                raise ConnectionError("stopped")
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("TLS handshake timed out")
            readable, writable, _ = select.select(read, write, [], min(POLL_S, left))
            if readable or writable:
                break
        if readable and not spoke:
            try:
                first = socket.socket.recv(tls, 1, socket.MSG_PEEK)  # the bytes on the wire: TLS does not notice
            except (ConnectionResetError, ConnectionAbortedError) as e:
                raise NotTls(f"no TLS: {e}") from None
            if first not in _TLS_FIRST:
                raise NotTls("closed on the TLS hello" if not first else "the answer is not TLS")
            spoke = True


def _closed_or_not_tls(e: OSError) -> bool:
    """For an answer so quick that do_handshake met it before the look at the first byte."""
    if isinstance(e, ssl.SSLError):
        return isinstance(e, ssl.SSLEOFError) or e.reason in _NOT_TLS_REASONS
    return isinstance(e, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
