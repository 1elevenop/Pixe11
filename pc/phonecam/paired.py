"""The phones this PC is paired with: F (the hash of the phone's certificate), a name and the token.

The token is stored only as DPAPI data, which the same Windows user on the same PC can read. A QSettings object
belongs to one thread: use a PairedPhones only on the thread that owns its settings.
"""

from __future__ import annotations

import base64
import ctypes
import functools
import logging
import re
import unicodedata
from ctypes import wintypes

from PySide6.QtCore import QSettings

logger = logging.getLogger("phonecam.paired")

F_LEN = 32
TOKEN_LEN = 32
MAX_NAME = 60
_ENTROPY = b"pixe11-paired-1"
_UI_FORBIDDEN = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
_KEY = re.compile(r"paired/([0-9a-f]{64})/(?:name|token)")
_DIRECTION = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))  # the caller keeps it alive during the call
    return _Blob(len(data), ctypes.addressof(buffer)), buffer


@functools.cache
def _windows() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """crypt32 and kernel32 with their signatures, set up once: each new WinDLL object costs memory."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob = ctypes.POINTER(_Blob)
    # The second argument is the description: a text going in, and never asked for coming out.
    for function, description in ((crypt32.CryptProtectData, wintypes.LPCWSTR),
                                  (crypt32.CryptUnprotectData, ctypes.c_void_p)):
        function.argtypes = (blob, description, blob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob)
        function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def _crypt(function: str, data: bytes) -> bytes:
    """CryptProtectData or CryptUnprotectData for the current user. OSError when Windows refuses."""
    crypt32, kernel32 = _windows()
    call = getattr(crypt32, function)

    data_in, _data_buffer = _blob(data)
    entropy, _entropy_buffer = _blob(_ENTROPY)
    out = _Blob()
    try:
        if not call(ctypes.byref(data_in), None, ctypes.byref(entropy), None, None, _UI_FORBIDDEN,
                    ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        if out.pbData:
            kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    """`data` encrypted for this Windows user. Raises OSError: nothing is ever stored unprotected."""
    return _crypt("CryptProtectData", data)


def unprotect(data: bytes) -> bytes | None:
    """What protect() was given, or None when `data` cannot be read by this user."""
    try:
        return _crypt("CryptUnprotectData", data)
    except OSError:
        return None


def _clean_name(name: object) -> str:
    """One line of at most MAX_NAME characters, without control and direction characters; never empty."""
    text = "".join(c for c in (name if isinstance(name, str) else "")
                   if c not in _DIRECTION and unicodedata.category(c) not in ("Cc", "Cs", "Zl", "Zp"))
    text = text.strip()[:MAX_NAME].strip()
    # Joiners stay (emoji and Devanagari need them), but a name of only invisible characters is no name.
    visible = any(unicodedata.category(c) != "Cf" and not c.isspace() for c in text)
    return text if visible else "Phone"


def _group(f: bytes) -> str:
    if len(f) != F_LEN:
        raise ValueError(f"f must be {F_LEN} bytes, not {len(f)}")
    return f"paired/{f.hex()}"


class PairedPhones:
    """The saved phones, under paired/<F as hex>/name and /token."""

    def __init__(self, settings: QSettings) -> None:
        self._settings = settings

    def get(self, f: bytes) -> bytes | None:
        """The token for the phone `f`, or None when it is not paired or its token cannot be read."""
        group = _group(f)
        if not (self._settings.contains(f"{group}/token") or self._settings.contains(f"{group}/name")):
            return None
        token = None
        stored = self._settings.value(f"{group}/token")
        if isinstance(stored, str):
            try:
                token = unprotect(base64.b64decode(stored, validate=True))
            except ValueError:  # not base64
                pass
        if token is None or len(token) != TOKEN_LEN:
            logger.warning("A saved pairing cannot be read on this PC; pair that phone again.")
            return None
        return token

    def save(self, f: bytes, name: str, token: bytes) -> None:
        """Store the pairing, over an earlier one of the same phone. OSError when the token cannot be protected."""
        group = _group(f)
        if len(token) != TOKEN_LEN:
            raise ValueError(f"token must be {TOKEN_LEN} bytes, not {len(token)}")
        stored = base64.b64encode(protect(token)).decode("ascii")  # first: a failure changes nothing
        self._settings.setValue(f"{group}/name", _clean_name(name))
        self._settings.setValue(f"{group}/token", stored)
        self._settings.sync()

    def remove(self, f: bytes) -> None:
        self._settings.remove(_group(f))
        self._settings.sync()

    def names(self) -> dict[bytes, str]:
        """Every saved phone, also one whose token cannot be read, so that the user can remove it."""
        found = {m[1] for key in self._settings.allKeys() if (m := _KEY.fullmatch(key))}
        return {bytes.fromhex(f): _clean_name(self._settings.value(f"paired/{f}/name")) for f in sorted(found)}
