"""What the window does to pair a phone: the panel, the conversation on its own thread, and the saved phones.

Everything here runs on the GUI thread, except _Run.work(). Each try is a _Run; an answer from one that is no longer the
current one is dropped, so a cancelled try can never save or connect."""
from __future__ import annotations

import json
import logging
import platform
import re
import secrets
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, QSettings, Signal

from . import pair_client, pairing
from .pair_client import Paired, PairError
from .pair_panel import PairPanel
from .paired import PairedPhones

log = logging.getLogger("phonecam.pair_flow")

ADDRESSES = "paired_at"  # setting: address -> F, as JSON
MAX_ADDRESSES = 50
MAX_CODES = 2  # QR codes in a row without the user: a window that nobody looks at must not ask the phone for ever
OPEN_ON_PHONE = "On the phone, tap Pair a PC. The same number then shows on both."
RAN_OUT = "The code has run out."
PROBLEMS = {
    "cancelled": "Pairing was cancelled on the phone. Nothing was saved.",
    "wrong": "The check between the phone and this PC failed. Nothing was saved. If it happens again, "
             "use another network or a USB cable.",
    "timeout": "The time ran out. Nothing was saved.",
    "lost": "The connection to the phone ended. Nothing was saved.",
    "full": "The phone has too many paired PCs. Remove one there under Paired PCs.",
}


@dataclass(frozen=True)
class Target:
    """A phone to connect to. `key` is the address as the user knows it: "usb:<serial>" or "host:port"."""
    host: str
    port: int
    key: str
    name: str | None = None  # from the list of phones found, None when it is not in it

    @property
    def shown_name(self) -> str:
        return self.name or self.key


class _Run(QObject):
    """One try. The signals take its results to the GUI thread."""

    digits = Signal(object, str, str)  # (run, digits, phone name)
    done = Signal(object, object, str)  # (run, Paired or None, reason)

    def __init__(self, target: Target, secret: bytes | None) -> None:
        super().__init__()
        self.target = target
        self.secret = secret  # None: by numbers
        self.cancel = threading.Event()
        self.confirmed = threading.Event()

    def work(self) -> None:
        paired, reason = None, ""
        name = platform.node() or "PC"
        try:
            if self.secret is not None:
                paired = pair_client.pair_qr(self.target.host, self.target.port, self.secret, name, self.cancel)
            else:
                paired = pair_client.pair_digits(self.target.host, self.target.port, name,
                                                 lambda digits, phone: self._emit(self.digits, digits, phone),
                                                 self.confirmed, self.cancel)
        except PairError as e:
            reason = e.reason
        except Exception:
            log.exception("pairing ended after an unexpected error")
            reason = "lost"
        self._emit(self.done, paired, reason)

    def _emit(self, signal, *args) -> None:
        try:
            signal.emit(self, *args)
        except RuntimeError:  # the window is gone
            pass


class PairFlow(QObject):
    changed = Signal()  # `active` changed
    paired = Signal(object)  # Target: saved, connect to it now

    def __init__(self, panel: PairPanel, settings: QSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.panel = panel
        self.phones = PairedPhones(settings)
        self._settings = settings
        self._target: Target | None = None  # set while the panel is open
        self._run: _Run | None = None
        self._codes = 0  # shown since the user last did something
        panel.cancelled.connect(self.cancel)
        panel.digits_wanted.connect(self._by_digits)
        panel.qr_wanted.connect(self._by_qr)
        panel.pair_again.connect(self._by_qr)
        panel.expired.connect(self._renew)
        panel.confirmed.connect(self._confirm)

    # -- the saved phones

    def tokens(self) -> dict[bytes, bytes]:
        """F -> token, for the client's thread, which must not touch the settings."""
        return {f: token for f in self.phones.names() if (token := self.phones.get(f)) is not None}

    def expected(self, target: Target) -> str | None:
        """The name of the saved phone that `target` should be, by its name or else by its address; or None."""
        saved = self.phones.names()
        if target.name is not None:
            name = re.sub(r" \(\d+\)$", "", target.name)  # the network adds " (2)" to a name that is taken
            return next((n for n in saved.values() if n == name), None)
        f = self._addresses().get(target.key)
        return saved.get(bytes.fromhex(f)) if f is not None else None

    def known(self, target: Target) -> bool:
        """This name or this address belongs to a saved phone: it must never be reached without encryption."""
        return self.expected(target) is not None or self.expected(Target("", 0, target.key)) is not None

    def any_saved(self) -> bool:
        return bool(self.phones.names())

    def remember(self, target: Target, f: bytes) -> None:
        """The phone `f` was reached at this address."""
        addresses = self._addresses()
        if addresses.get(target.key) != f.hex():
            addresses.pop(target.key, None)
            addresses[target.key] = f.hex()  # the newest last
            self._settings.setValue(ADDRESSES, json.dumps(dict(list(addresses.items())[-MAX_ADDRESSES:])))

    def _addresses(self) -> dict[str, str]:
        try:
            stored = json.loads(self._settings.value(ADDRESSES, "{}", type=str))
        except ValueError:
            return {}
        if not isinstance(stored, dict):
            return {}
        return {k: v for k, v in stored.items() if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)}

    # -- pairing

    @property
    def active(self) -> bool:
        return self._target is not None

    def open(self, target: Target, f: bytes | None) -> None:
        """Pair with `target`, whose certificate `f` cannot be used: not saved here, or removed on the phone."""
        self._stop_run()
        self._target = target
        name = self.expected(target)
        if f is not None and f not in self.phones.names() and name is not None:
            self.panel.show_changed_phone(name)
        else:
            self._by_qr()
        self.changed.emit()

    def cancel(self) -> None:
        """Ends whatever goes on and closes the panel. Safe to call at any time."""
        self._stop_run()
        self.panel.hide()
        if self._target is not None:
            self._target = None
            self.changed.emit()

    def _by_qr(self) -> None:
        self._codes = 0
        self._renew()

    def _renew(self) -> None:
        if self._target is None:
            return
        if self._codes >= MAX_CODES:
            self._stop_run()
            self.panel.show_problem(RAN_OUT, again=True)
            return
        self._codes += 1
        secret = secrets.token_bytes(pairing.SECRET_LEN)
        self._start(secret)
        self.panel.show_qr(pairing.qr_text(secret, platform.node() or "PC"), self._target.shown_name)

    def _by_digits(self) -> None:
        if self._target is None:
            return
        self._start(None)
        self.panel.show_waiting(OPEN_ON_PHONE)

    def _confirm(self) -> None:
        if self._run is not None:
            self._run.confirmed.set()

    def _start(self, secret: bytes | None) -> None:
        self._stop_run()
        self._run = run = _Run(self._target, secret)
        run.digits.connect(self._on_digits)
        run.done.connect(self._on_done)
        threading.Thread(target=run.work, name="phonecam-pair", daemon=True).start()

    def _stop_run(self) -> None:
        run, self._run = self._run, None
        if run is not None:
            run.cancel.set()

    def _on_digits(self, run: _Run, digits: str, phone_name: str) -> None:
        if run is self._run:
            self.panel.show_digits(digits, phone_name or run.target.shown_name)

    def _on_done(self, run: _Run, paired: Paired | None, reason: str) -> None:
        if run is not self._run:
            return
        self._run = None
        if paired is None:
            log.info("not paired: %s", reason)
            if reason == "timeout" and run.secret is not None:
                self._renew()  # as when the panel's own clock runs out
            else:
                self.panel.show_problem(PROBLEMS.get(reason, PROBLEMS["lost"]), again=True)
            return
        try:
            self.phones.save(paired.f, paired.name, paired.token)
        except OSError as e:
            log.warning("the pairing was not saved: %s", e)
            self.panel.show_problem(f"The pairing could not be saved on this PC: {e}", again=True)
            return
        self.remember(run.target, paired.f)
        self.cancel()
        self.paired.emit(run.target)
