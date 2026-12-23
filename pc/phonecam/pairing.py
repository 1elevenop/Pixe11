"""Pairing calculations: proofs, the 6 digits and the QR text. No I/O.

The Android copy is net/PairingProof.kt; protocol/pairing_vectors.json checks both.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import quote, unquote

SECRET_LEN = 16
HASH_LEN = 32  # F and both nonces
MAX_QR_NAME = 24  # characters after percent encoding; a long code is hard to scan
_QR_PREFIX = "pixe11:1:"
# The repeat is bounded because the Kotlin copy of this pattern needs it.
_QR = re.compile(
    _QR_PREFIX + r"([0-9a-f]{32}):((?:[A-Za-z0-9._~-]|%%[0-9A-F]{2}){0,%d})" % MAX_QR_NAME
)


def _check(value: bytes, length: int, name: str) -> None:
    if len(value) != length:
        raise ValueError(f"{name} must be {length} bytes, not {len(value)}")


def _check_exchange(f: bytes, np: bytes, nh: bytes) -> None:
    _check(f, HASH_LEN, "f")
    _check(np, HASH_LEN, "np")
    _check(nh, HASH_LEN, "nh")


def proof(secret: bytes, who: str, f: bytes, np: bytes, nh: bytes) -> bytes:
    """What `who` ("pc" or "phone") sends to show that it knows the QR secret."""
    _check(secret, SECRET_LEN, "secret")
    if who not in ("pc", "phone"):
        raise ValueError('who must be "pc" or "phone"')
    _check_exchange(f, np, nh)
    return hmac.digest(secret, who.encode() + f + np + nh, "sha256")


def commit(nh: bytes) -> bytes:
    _check(nh, HASH_LEN, "nh")
    return hashlib.sha256(b"commit" + nh).digest()


def digits(f: bytes, np: bytes, nh: bytes) -> str:
    _check_exchange(f, np, nh)
    first = hashlib.sha256(b"digits" + f + np + nh).digest()[:4]
    return f"{int.from_bytes(first, 'big') % 1_000_000:06d}"


def qr_text(secret: bytes, name: str) -> str:
    """The text of the QR code. A long name is cut between characters."""
    _check(secret, SECRET_LEN, "secret")
    encoded = ""
    for char in name:
        piece = quote(char, safe="", errors="replace")  # a lone surrogate: "?", as Kotlin
        if len(encoded) + len(piece) > MAX_QR_NAME:
            break
        encoded += piece
    return f"{_QR_PREFIX}{secret.hex()}:{encoded}"


def parse_qr(text: str) -> tuple[bytes, str] | None:
    """(secret, name), or None for any text that qr_text cannot produce."""
    match = _QR.fullmatch(text)
    if match is None:
        return None
    secret, name = bytes.fromhex(match[1]), unquote(match[2])
    # Writing it again catches a long name, bad UTF-8 and needless escapes.
    return (secret, name) if qr_text(secret, name) == text else None
