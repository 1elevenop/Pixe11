"""The saved phones: DPAPI and the paired/ settings keys. Every QSettings here is a temporary ini file."""

import base64
import ctypes
import json
import logging
import os
import shutil
import stat
from ctypes import wintypes
from types import SimpleNamespace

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


@pytest.mark.parametrize("function, call", [
    ("CryptProtectData", protect), ("CryptUnprotectData", unprotect),
])
def test_dpapi_flags_are_ui_forbidden_only(monkeypatch, function, call):
    """0x1 and nothing else: with 0x4 (LOCAL_MACHINE) every user of the PC could decrypt the token."""
    flags = []

    def fake(*args):
        flags.append(args[5])
        return 0  # refused: nothing to read back or free

    monkeypatch.setattr(paired, "_windows", lambda: (SimpleNamespace(**{function: fake}), None))
    try:
        call(TOKEN)
    except OSError:
        pass
    assert flags == [0x1]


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


def test_the_entropy_is_the_fixed_one():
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
    assert phones.names() == {F: "Old"}  # nothing half written that a later sync would take to the disk
    again = reread(path)
    assert again.names() == {F: "Old"}
    assert again.get(F) == TOKEN


@pytest.mark.parametrize("given, kept", [
    ("Galaxy\x00 S\x7f25\x9f", "Galaxy S25"),
    ("Galaxy\nS25", "Galaxy S25"),
    ("a\tb\r\nc\vd\fe\x85f\u2028g\u2029h", "a b c d e f g h"),
    ("  My    phone \n\n 2  ", "My phone 2"),
    ("x" * 59 + "\u200d\U0001F4BB", "x" * 59),
    ("x" * 57 + " \u200d \U0001F4BB", "x" * 57),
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


def test_upper_case_key(phones, settings, path):
    phones.save(F2, "B", TOKEN2)
    stored = base64.b64encode(protect(TOKEN)).decode()
    settings.setValue(f"paired/{F.hex().upper()}/name", "Upper")
    settings.setValue(f"paired/{F.hex().upper()}/token", stored)
    assert phones.get(F) == TOKEN
    assert phones.names() == {F: "Upper", F2: "B"}
    phones.save(F, "New", TOKEN2)
    assert reread(path).names() == {F: "New", F2: "B"}
    assert reread(path).get(F) == TOKEN2
    phones.remove(F)
    assert reread(path).names() == {F2: "B"}


def test_both_spellings_in_one_file(path):
    low, up = F.hex(), F.hex().upper()
    path.write_text(f"[paired]\n{up}\\name=Upper\n{up}\\token=x\n{low}\\name=Lower\n{low}\\token=y\n",
                    encoding="ascii")
    phones = PairedPhones(ini(path))
    assert list(phones.names()) == [F]
    phones.remove(F)
    assert phones.names() == {}
    assert low not in path.read_text().lower()


@pytest.fixture
def read_only(path):
    """Call it to stop the disk from taking changes to the settings file, and again (False) to allow them."""
    def switch(on=True):
        os.chmod(path, stat.S_IREAD if on else stat.S_IREAD | stat.S_IWRITE)

    yield switch
    if path.exists():
        switch(False)


@pytest.mark.parametrize("change", [
    lambda phones: phones.save(F, "New", TOKEN2),
    lambda phones: phones.save(F2, "Other", TOKEN2),
    lambda phones: phones.remove(F),
], ids=["overwrite", "new phone", "remove"])
def test_a_failed_write_raises_and_changes_nothing(phones, settings, path, read_only, change):
    phones.save(F, "Old", TOKEN)
    read_only()
    settings.setValue("window/unsynced", "mine")
    with pytest.raises(OSError) as error:
        change(phones)
    assert F.hex() not in str(error.value) and F2.hex() not in str(error.value)
    assert phones.names() == {F: "Old"}
    assert phones.get(F) == TOKEN
    assert phones.get(F2) is None
    assert settings.value("window/unsynced") == "mine"
    read_only(False)
    settings.sync()  # whatever was left pending goes out now
    again = reread(path)
    assert again.names() == {F: "Old"}
    assert again.get(F) == TOKEN
    assert ini(path.with_name("copy.ini")).value("window/unsynced") == "mine"
    change(phones)  # the earlier failure does not stick
    assert reread(path).names() != {F: "Old"}


@pytest.mark.parametrize("remove", [False, True], ids=["save", "remove"])
def test_a_change_keeps_what_others_have_not_synced(phones, settings, path, remove):
    phones.save(F, "A", TOKEN)
    settings.setValue("window/unsynced", "mine")
    if remove:
        phones.remove(F)
    else:
        phones.save(F2, "B", TOKEN2)
    assert settings.value("window/unsynced") == "mine"
    reread(path)
    assert ini(path.with_name("copy.ini")).value("window/unsynced") == "mine"
    assert phones.names() == ({} if remove else {F: "A", F2: "B"})


def test_removing_an_unknown_phone_needs_no_write(phones, settings, path, read_only):
    phones.save(F, "A", TOKEN)
    read_only()
    settings.setValue("window/unsynced", "mine")
    phones.remove(F2)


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

    rounds(50)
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
