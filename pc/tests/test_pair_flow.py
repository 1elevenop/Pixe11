"""Pairing in the window: Connect to a phone that is new, saved, changed or old."""
import time
from pathlib import Path

import pytest

from phonecam import pair_client, pairing, ui
from phonecam.discovery import FoundPhone
from phonecam.pair_flow import Target
from tools.fake_phone import FakePhone

from tests.test_ui import make_window, pump, qapp, settings  # noqa: F401  (fixtures)

OTHER_CERT = Path(__file__).parent / "data" / "test-phone-2.pem"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(pair_client, "RETRY_S", 0.05)


@pytest.fixture
def start():
    phones = []

    def make(**options) -> FakePhone:
        options.setdefault("tls", True)
        phones.append(FakePhone(**options))
        phones[-1].window.set()
        phones[-1].start()
        return phones[-1]

    yield make
    for phone in phones:
        phone.stop()


@pytest.fixture
def win(qapp, settings):
    win, _ = make_window(settings)
    win.show()
    yield win
    win.close()


def address(phone) -> str:
    return f"127.0.0.1:{phone.port}"


def state(win) -> str:
    return win.pair_panel._state if win.pair_panel.isVisible() else ""


def found(win, phone, name=None) -> None:
    win._on_phones([FoundPhone(name or phone.name, "127.0.0.1", phone.port, True)])


def pair(qapp, win, phone) -> None:
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    phone.scanned = win.pair_flow._run.secret
    assert pump(qapp, lambda: win.state_label.text() == "Streaming", 8), win.state_label.text()


def test_a_new_phone_pairs_by_qr_and_streams(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    assert phone.auths == [] and win._pipeline.phone_f is None
    assert not win.connect_button.isEnabled() and win.disconnect_button.isEnabled()
    assert win.pair_panel.geometry() == win.preview.rect()
    phone.scanned = win.pair_flow._run.secret
    assert pump(qapp, lambda: win.state_label.text() == "Streaming", 8)
    assert state(win) == "" and win.disconnect_button.isEnabled()
    assert win.pair_flow.phones.names() == {phone.fingerprint: "Fake phone"}


def test_a_saved_phone_needs_no_panel(qapp, win, start):
    phone = start()
    pair(qapp, win, phone)
    win.disconnect_button.click()
    assert pump(qapp, win.connect_button.isEnabled, 3)
    phone.pair_starts.clear()
    win.connect_button.click()
    assert pump(qapp, lambda: win.state_label.text() == "Streaming", 5)
    assert not phone.pair_starts and state(win) == ""


def test_by_numbers(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    win.pair_panel.compare_button.click()
    assert state(win) == "waiting"
    assert pump(qapp, lambda: state(win) == "digits", 5)
    assert win.pair_panel.digits_label.text() == f"{phone.digits[:3]} {phone.digits[3:]}"
    assert win.pair_panel.name_label.toolTip() == "Fake phone" or "Fake phone" in win.pair_panel.name_label.text()
    phone.digits_ok.set()
    win.pair_panel.match_button.click()
    assert pump(qapp, lambda: win.state_label.text() == "Streaming", 8)


def test_back_from_numbers_to_the_code(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    first = win.pair_flow._run
    win.pair_panel.compare_button.click()
    assert pump(qapp, lambda: state(win) == "digits", 5)
    win.pair_panel.scan_button.click()
    assert state(win) == "qr" and first.cancel.is_set()
    assert win.pair_flow._run.secret not in (None, first.secret)  # a secret is shown once


def test_an_expired_code_gets_a_new_secret(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    old = win.pair_flow._run
    win.pair_panel.expired.emit()
    assert old.cancel.is_set() and win.pair_flow._run.secret != old.secret
    phone.scanned = win.pair_flow._run.secret
    assert pump(qapp, lambda: win.state_label.text() == "Streaming", 8)


@pytest.mark.parametrize("end", ["disconnect_button", "cancel", "source", "close"])
def test_leaving_ends_the_pairing(qapp, win, start, end):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr" and phone.pair_starts, 5)
    run = win.pair_flow._run
    if end == "disconnect_button":
        win.disconnect_button.click()
    elif end == "cancel":
        win.pair_panel.cancel_button.click()
    elif end == "source":
        win.source_seg.setCurrentIndex(win.source_seg.findData("image"))
    else:
        win.close()
    assert run.cancel.is_set() and not win.pair_flow.active and not win.pair_panel.isVisible()
    assert win.connect_button.isEnabled() and not win.disconnect_button.isEnabled()
    phone.scanned = run.secret
    time.sleep(0.3)
    qapp.processEvents()
    assert not win.pair_flow.phones.names() and not phone.tokens


def test_a_late_result_is_dropped(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    run = win.pair_flow._run
    win.pair_panel.cancel_button.click()
    run.done.emit(run, pair_client.Paired(phone.fingerprint, "X", bytes(32)), "")
    run.digits.emit(run, "123456", "X")
    qapp.processEvents()
    assert not win.pair_flow.phones.names() and not win.pair_panel.isVisible()


def test_the_phone_gives_up(qapp, win, start):
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr" and phone.pair_starts, 5)
    pump(qapp, lambda: False, 0.1)
    phone.window.clear()
    assert pump(qapp, lambda: state(win) == "problem", 5)
    assert "cancelled on the phone" in win.pair_panel.text_label.text()
    phone.window.set()
    win.pair_panel.again_button.click()
    assert state(win) == "qr"


def test_a_pairing_that_cannot_be_stored(qapp, win, start, monkeypatch):
    phone = start()

    def fail(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(win.pair_flow.phones, "save", fail)
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    phone.scanned = win.pair_flow._run.secret
    assert pump(qapp, lambda: state(win) == "problem", 5)
    assert "disk full" in win.pair_panel.text_label.text() and not win._connected


def test_another_phone_under_a_saved_name(qapp, win, start):
    phone = start()
    found(win, phone)
    pair(qapp, win, phone)
    win._disconnect()
    fake = start(cert=OTHER_CERT)
    found(win, fake, "Fake phone (2)")  # the network's name for the second one
    win.connect_to(address(fake), "")
    assert pump(qapp, lambda: state(win) == "changed", 5)
    assert not fake.auths and not fake.pair_starts  # nothing is sent before the user decides
    win.pair_panel.again_button.click()
    assert state(win) == "qr"


def test_another_phone_at_a_saved_address(qapp, win, start):
    phone = start()
    pair(qapp, win, phone)
    win._disconnect()
    phone.stop()
    fake = start(cert=OTHER_CERT, port=phone.port)
    win.connect_to(address(fake), "")
    assert pump(qapp, lambda: state(win) == "changed", 5)
    win._disconnect()
    found(win, fake, "Another phone")  # it got the address of the saved one, and says so
    win.connect_to(address(fake), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)


def test_removed_on_the_phone_pairs_again(qapp, win, start):
    phone = start()
    pair(qapp, win, phone)
    win._disconnect()
    phone.tokens.clear()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)  # the same phone, so no warning


# -- old versions

def test_old_versions_are_off_by_default(qapp, win, start):
    phone = start(tls=False)
    assert not win.allow_old() and not win.settings_panel.allow_old.isChecked()
    assert not win.code_edit.isVisibleTo(win)
    win.connect_to(address(phone), phone.code)
    assert pump(qapp, lambda: "This version is not encrypted" in win.message_label.text(), 5)
    assert win.message_label.text().startswith("Update Pixe11 on the phone.")
    assert phone.auths == [] and win.connect_button.isEnabled()


def test_an_allowed_old_version_says_that_it_is_not_encrypted(qapp, win, start):
    phone = start(tls=False)
    win.settings_panel.allow_old.setChecked(True)
    assert win.allow_old() and win.code_edit.isVisibleTo(win)
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: "4-digit code" in win.message_label.text(), 5)
    assert phone.auths == []  # an empty code would count as a wrong one
    win.connect_to(address(phone), phone.code)
    assert pump(qapp, lambda: win.state_label.text() == "Streaming · Not encrypted", 5)
    win.settings_panel.allow_old.setChecked(False)
    assert not win._connected and not win.code_edit.isVisibleTo(win)


@pytest.mark.parametrize("by_name", [True, False])
def test_a_saved_phone_is_never_reached_in_the_old_protocol(qapp, win, start, by_name):
    phone = start()
    pair(qapp, win, phone)
    win._disconnect()
    phone.stop()
    win.set_allow_old(True)
    old = start(tls=False, port=0 if by_name else phone.port)
    if by_name:
        found(win, old, phone.name)
    win.connect_to(address(old), old.code)
    assert pump(qapp, lambda: "Update Pixe11 on the phone" in win.message_label.text(), 6)
    assert old.auths == [] and "Allow old versions" not in win.message_label.text()


def test_the_list_marks_old_versions(qapp, win):
    win._on_phones([FoundPhone("New", "10.0.0.1", 4747, True), FoundPhone("Old", "10.0.0.2", 4747)])
    assert [win.phone_list.item(i).text().split("\n")[0] for i in range(2)] == ["New", "Old (old version)"]


def test_addresses_are_limited_and_damage_is_ignored(qapp, win, settings):
    flow = win.pair_flow
    for i in range(60):
        flow.remember(Target("h", 1, f"h:{i}"), bytes([i]) * 32)
    assert len(flow._addresses()) == 50 and "h:59" in flow._addresses()
    for bad in ("[]", "{", '{"a": 5, "b": "zz"}'):
        settings.setValue("paired_at", bad)
        assert flow._addresses() == {} and flow.expected(Target("h", 1, "a")) is None


def test_a_cable_phone_is_remembered_by_its_serial(qapp, win):
    flow = win.pair_flow
    flow.phones.save(b"\x01" * 32, "Redmi", bytes(32))
    flow.remember(Target("127.0.0.1", 5000, "usb:s1"), b"\x01" * 32)
    assert flow.known(Target("127.0.0.1", 6000, "usb:s1"))
    assert not flow.known(Target("127.0.0.1", 5000, "usb:s2"))


def test_codes_end_when_nobody_looks(qapp, win, start, monkeypatch):
    """A window in the tray must not ask the phone for ever: it would be in the way of other PCs."""
    monkeypatch.setattr(pair_client, "WINDOW_S", 0.3)
    monkeypatch.setattr(pair_client.pair_qr, "__kwdefaults__", {"window": 0.3})
    phone = start()
    win.connect_to(address(phone), "")
    assert pump(qapp, lambda: state(win) == "qr", 5)
    win.hide()
    assert pump(qapp, lambda: win.pair_panel._state == "problem", 5)
    assert win.pair_flow._run is None
    count = len(phone.pair_starts)
    pump(qapp, lambda: False, 0.5)
    assert len(phone.pair_starts) == count
    win.show()
    win.pair_panel.again_button.click()
    assert state(win) == "qr"


@pytest.mark.parametrize("yes", [True, False])
def test_with_a_saved_phone_each_old_address_is_asked_for(qapp, win, start, monkeypatch, yes):
    """The device at a new address could be the saved phone, or play it: the switch alone is no consent."""
    pair(qapp, win, start())
    win._disconnect()
    win.set_allow_old(True)
    asked = []
    monkeypatch.setattr(win, "_ask_old", lambda target: asked.append(target.key) or yes)
    old = start(tls=False)
    win.connect_to(address(old), old.code)
    if yes:
        assert pump(qapp, lambda: win.state_label.text() == "Streaming · Not encrypted", 8)
        win._disconnect()
        win.connect_to(address(old), old.code)  # the answer is kept
        assert pump(qapp, lambda: win.state_label.text() == "Streaming · Not encrypted", 8)
    else:
        assert pump(qapp, lambda: asked, 8)
        pump(qapp, lambda: False, 0.3)
        assert old.auths == [] and not win._connected  # not even the code was sent
    assert asked == [address(old)]
    win.set_allow_old(False)
    win.set_allow_old(True)
    assert not win._old_approved()


def test_a_second_name_does_not_hide_a_saved_phone(qapp, win, start):
    phone = start()
    pair(qapp, win, phone)
    win._disconnect()
    win.set_allow_old(True)
    fake = start(tls=False)
    win._on_phones([FoundPhone("AAA", "127.0.0.1", fake.port), FoundPhone(phone.name, "127.0.0.1", fake.port)])
    win.connect_to(address(fake), fake.code)
    assert pump(qapp, lambda: "Update Pixe11 on the phone" in win.message_label.text(), 6)
    assert fake.auths == []
