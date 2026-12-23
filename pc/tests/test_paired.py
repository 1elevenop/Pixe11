"""The saved phones: DPAPI and the paired/ settings keys. Every QSettings here is a temporary ini file."""

import base64
import ctypes
import json
import logging
import shutil
from ctypes import wintypes

import pytest
from PySide6.QtCore import QSettings

from phonecam import paired
from phonecam.paired import PairedPhones, protect, unprotect
from phonecam.presets import PresetStore

F = bytes(range(32))
F2 = bytes(range(32, 64))
TOKEN = bytes(range(100, 132))
TOKEN2 = bytes(range(160, 192))


def ini(path) -> QSettings:
    return QSettings(str(path), QSettings.Format.IniFormat)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "s.ini"


@pytest.fixture
def settings(path):
    return ini(path)


@pytest.fixture
def phones(settings):
    return PairedPhones(settings)


def reread(path) -> PairedPhones:
    """What is really in the file: Qt shares one in-memory copy between QSettings objects of one path."""
    copy = path.with_name("copy.ini")
    shutil.copyfile(path, copy)
    return PairedPhones(ini(copy))


def test_protect_round_trip():
    blob = protect(TOKEN)
    assert TOKEN not in blob
    assert unprotect(blob) == TOKEN


def test_unprotect_of_rubbish_is_none():
    assert unprotect(b"") is None
    assert unprotect(b"not a DPAPI blob") is None
    blob = bytearray(protect(TOKEN))
    blob[-1] ^= 1
    assert unprotect(bytes(blob)) is None


def test_round_trip_through_the_file(phones, path):
    phones.save(F, "Galaxy S25", TOKEN)
    again = reread(path)
    assert again.get(F) == TOKEN
    assert again.names() == {F: "Galaxy S25"}
    assert again.get(F2) is None


def test_settings_hold_no_plain_token(phones, path):
    phones.save(F, "Phone A", TOKEN)
    text = path.read_bytes()
    assert b"paired" in text and F.hex().encode() in text
    assert TOKEN not in text
    assert TOKEN.hex().encode() not in text.lower()
    assert base64.b64encode(TOKEN).rstrip(b"=") not in text
    assert base64.urlsafe_b64encode(TOKEN).rstrip(b"=") not in text


def test_same_name_two_phones(phones, path):
    phones.save(F, "Galaxy", TOKEN)
    phones.save(F2, "Galaxy", TOKEN2)
    again = reread(path)
    assert again.names() == {F: "Galaxy", F2: "Galaxy"}
    assert again.get(F) == TOKEN
    assert again.get(F2) == TOKEN2


def test_remove(phones, path):
    phones.save(F, "A", TOKEN)
    phones.save(F2, "B", TOKEN2)
    phones.remove(F)
    again = reread(path)
    assert again.get(F) is None
    assert again.names() == {F2: "B"}
    assert F.hex().encode() not in path.read_bytes()
    phones.remove(F)  # not there: nothing happens


def test_overwrite(phones, path):
    phones.save(F, "Old", TOKEN)
    phones.save(F, "New", TOKEN2)
    again = reread(path)
    assert again.get(F) == TOKEN2
    assert again.names() == {F: "New"}


@pytest.mark.parametrize("bad", [b"", bytes(31), bytes(33)])
def test_wrong_lengths(phones, settings, bad):
    with pytest.raises(ValueError):
        phones.save(bad, "x", TOKEN)
    with pytest.raises(ValueError):
        phones.save(F, "x", bad)
    with pytest.raises(ValueError):
        phones.get(bad)
    with pytest.raises(ValueError):
        phones.remove(bad)
    assert settings.allKeys() == []


def other_entropy(monkeypatch) -> str:
    with monkeypatch.context() as m:
        m.setattr(paired, "_ENTROPY", b"another program")
        return base64.b64encode(protect(TOKEN)).decode()


@pytest.mark.parametrize("damage", [
    "", "!!!not base64!!!", "QUJD", "a, b", "é", "other entropy", "short token", "missing",
])
def test_unreadable_token_means_not_paired(phones, settings, monkeypatch, caplog, damage):
    phones.save(F, "Galaxy", TOKEN)
    key = f"paired/{F.hex()}/token"
    good = settings.value(key)
    if damage == "other entropy":
        settings.setValue(key, other_entropy(monkeypatch))
    elif damage == "short token":
        settings.setValue(key, base64.b64encode(protect(b"short")).decode())
    elif damage == "missing":
        settings.remove(key)
    elif damage == "a, b":
        settings.setValue(key, ["a", "b"])
    else:
        settings.setValue(key, damage)
    with caplog.at_level(logging.DEBUG, logger="phonecam.paired"):
        assert phones.get(F) is None
    assert len(caplog.records) == 1
    line = caplog.records[0].getMessage()
    assert "\n" not in line and good not in line
    assert TOKEN.hex() not in line and (not damage or damage not in line)
    assert phones.names() == {F: "Galaxy"}  # still listed, so the user can remove it


def test_the_entropy_is_the_fixed_one(phones, settings):
    assert paired._ENTROPY == b"pixe11-paired-1"


def test_never_paired_logs_nothing(phones, caplog):
    with caplog.at_level(logging.DEBUG, logger="phonecam.paired"):
        assert phones.get(F) is None
    assert caplog.records == []


def test_dpapi_failure_stores_nothing(phones, path, monkeypatch):
    phones.save(F, "Old", TOKEN)

    def broken(*_a):
        raise OSError("DPAPI")

    monkeypatch.setattr(paired, "_crypt", broken)
    with pytest.raises(OSError):
        phones.save(F, "New", TOKEN2)
    with pytest.raises(OSError):
        phones.save(F2, "Other", TOKEN2)
    monkeypatch.undo()
    again = reread(path)
    assert again.names() == {F: "Old"}
    assert again.get(F) == TOKEN


@pytest.mark.parametrize("given, kept", [
    ("Galaxy\x00 S\n25\x7f\x85", "Galaxy S25"),
    ("\u202eevil\u202c \u2066x\u2069\u200e\u200f\u061c\u2028", "evil x"),
    ("\ud800ok", "ok"),
    ("x" * 100, "x" * 60),
    ("a" * 59 + " b", "a" * 59),
    ("", "Phone"),
    ("  \n\u202e ", "Phone"),
    ("\u200b\u200d", "Phone"),
    # joiners are part of emoji and Devanagari text: kept
    ("\U0001F468\u200d\U0001F4BB \u0915\u094d\u200d\u0937", "\U0001F468\u200d\U0001F4BB \u0915\u094d\u200d\u0937"),
    ("@Invalid(), a \"b\" = c", "@Invalid(), a \"b\" = c"),
])
def test_names_are_cleaned(phones, path, given, kept):
    phones.save(F, given, TOKEN)
    assert reread(path).names() == {F: kept}


def test_a_hand_edited_name_is_cleaned_on_reading(phones, settings):
    phones.save(F, "A", TOKEN)
    settings.setValue(f"paired/{F.hex()}/name", "\u202eA\n")
    assert phones.names() == {F: "A"}
    settings.remove(f"paired/{F.hex()}/name")
    assert phones.names() == {F: "Phone"}


def test_other_keys_are_not_phones(phones, settings):
    settings.setValue("paired/nonsense/name", "x")
    settings.setValue("paired/" + "a" * 62 + "/name", "x")
    settings.setValue("paired/" + "a b " * 16 + "/name", "x")
    settings.setValue("effects/preset", "x")
    assert phones.names() == {}


def _private_bytes() -> int:
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in (
                "peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged", "nonpaged",
                "pagefile", "peak_pagefile", "private")]

    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
    counters = Counters(cb=ctypes.sizeof(Counters))
    assert psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return counters.private


def test_no_memory_growth():
    data = bytes(64 * 1024)  # big, so buffers that are not freed show: 1000 rounds would leak 128 MB

    def rounds(n):
        for _ in range(n):
            assert unprotect(protect(data)) == data

    rounds(500)  # Windows grows its heaps over the first few hundred calls
    before = _private_bytes()
    rounds(1000)
    assert _private_bytes() - before < 8 * 1024 * 1024


def test_presets_hold_nothing_from_paired(tmp_path):
    """A preset file with pairing keys in it (by mistake or on purpose) loses them on import and export."""
    fake = {f"paired/{F.hex()}/name": "Galaxy", f"paired/{F.hex()}/token": "c2VjcmV0"}
    source = tmp_path / "in.json"
    source.write_text(json.dumps({
        "pixe11_preset": 1, "name": "Mine", "values": {"contrast": 5, **{k: 1 for k in fake}},
        "paired": {F.hex(): {"name": "Galaxy", "token": "c2VjcmV0"}}, **fake,
    }), encoding="utf-8")
    store = PresetStore(tmp_path / "presets")
    store.import_file(source)
    store.export_file("Mine", tmp_path / "out.json")
    files = [tmp_path / "out.json", *(tmp_path / "presets").glob("*.json")]
    assert len(files) == 2
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert set(json.loads(text)) == {"pixe11_preset", "name", "values"}
        assert "paired" not in text and F.hex() not in text and "c2VjcmV0" not in text
