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
_KEY = re.compile(r"paired/([0-9a-fA-F]{64})/(?:name|token)")
_DIRECTION = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_BREAKS = frozenset("\t\n\v\f\r\x85\u2028\u2029")  # they separate words: a space takes their place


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
    text = "".join(" " if c in _BREAKS else c for c in (name if isinstance(name, str) else "")
                   if c in _BREAKS or (c not in _DIRECTION and unicodedata.category(c) not in ("Cc", "Cs")))
    text = re.sub(" {2,}", " ", text).strip()[:MAX_NAME]
    text = re.sub(r"[\s\u200d]+$", "", text)  # the cut can end on a space or on a joiner with nothing to join
    # Joiners stay (emoji and Devanagari need them), but a name of only invisible characters is no name.
    visible = any(unicodedata.category(c) != "Cf" and not c.isspace() for c in text)
    return text if visible else "Phone"


def _group(f: bytes) -> str:
    if len(f) != F_LEN:
        raise ValueError(f"f must be {F_LEN} bytes, not {len(f)}")
    return f"paired/{f.hex()}"


def _keys(settings: QSettings, f: bytes) -> list[str]:
    """The stored keys of the phone `f`, however their hex is spelled."""
    return [key for key in settings.allKeys() if (m := _KEY.fullmatch(key)) and m[1].lower() == f.hex()]


def _replace(settings: QSettings, f: bytes, values: dict[str, object]) -> None:
    """Remove what is stored for `f`, then set `values`. In this order: keys ignore case on Windows."""
    for group in {key.rsplit("/", 1)[0] for key in _keys(settings, f)}:
        settings.remove(group)  # the group, not its keys: the registry would keep an empty key with F in its name
    for key, value in values.items():
        settings.setValue(key, value)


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
        """Store the pairing, over an earlier one of the same phone.

        Raises OSError when the token cannot be protected or the change did not reach the disk; what was saved
        before stays as it was.
        """
        group = _group(f)
        if len(token) != TOKEN_LEN:
            raise ValueError(f"token must be {TOKEN_LEN} bytes, not {len(token)}")
        stored = base64.b64encode(protect(token)).decode("ascii")  # first: a failure changes nothing
        self._write(f, {f"{group}/name": _clean_name(name), f"{group}/token": stored})

    def remove(self, f: bytes) -> None:
        """Forget the phone `f`. Raises OSError when the change did not reach the disk; the pairing then stays."""
        _group(f)  # only the length check
        self._write(f, {})

    def names(self) -> dict[bytes, str]:
        """Every saved phone, also one whose token cannot be read, so that the user can remove it."""
        found = {m[1].lower() for key in self._settings.allKeys() if (m := _KEY.fullmatch(key))}
        return {bytes.fromhex(f): _clean_name(self._settings.value(f"paired/{f}/name")) for f in sorted(found)}

    def _write(self, f: bytes, values: dict[str, str]) -> None:
        """Put `values` in place of what is stored for `f`, or undo that and raise OSError."""
        # A new object for the same store: status() keeps its first error for good, so the owner's cannot tell
        # whether this write worked. Both see the same values, also those the owner has not synced yet.
        disk = QSettings(self._settings.fileName(), self._settings.format())
        disk.setFallbacksEnabled(False)
        old = {key: disk.value(key) for key in _keys(disk, f)}
        if not old and not values:
            return
        _replace(disk, f, values)
        disk.sync()
        # The registry may not report a failed delete in status(), so look at what is there too.
        if (disk.status() == QSettings.Status.NoError and len(_keys(disk, f)) == len(values)
                and all(disk.value(key) == value for key, value in values.items())):
            return
        _replace(disk, f, old)
        disk.sync()
        raise OSError("The pairing could not be written to the disk.")
