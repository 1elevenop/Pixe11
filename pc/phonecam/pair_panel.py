"""The pairing panel over the preview: the QR code, the 6 digits, and what went wrong.

It only shows what it is given and reports the user's choice. The secret is made elsewhere; here only the
code's modules exist, and only while they are on screen (`QrCode.clear`)."""
from __future__ import annotations

import math
import time
from html import escape

import segno
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QBoxLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .theme import SPACE, mono, qcolor, set_props

QUIET = 4  # modules of white around the code: the standard asks for 4
CODE_W = 385  # px at 100 % scaling, quiet zone included: about 100 mm on a normal monitor
SMALL_W = 246  # 65 mm, the smallest that scanned well; below it the words scroll instead
WORDS_W = 315  # the text column beside the code: its sentence on one line
MESSAGE_W = 360  # the text column when there is no code
SCROLLBAR = 8  # its width in the stylesheet

SCAN = "On the phone, tap Pair a PC and scan this code."
RENEW = "This code has run out. Getting a new one."
COMPARE = "Is this the same number on the phone?"
CONFIRMED = "Now confirm on the phone too."
CHANGED = "This is not the phone you paired. Pair again only if you reinstalled Pixe11 on it."
WAIT = "Waiting for the phone."


def _plain_name(name: str) -> str:
    """A name from another device on one line, without control and direction characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in name).split())


class QrCode(QWidget):
    """A QR code in whole device pixels, black on white in every theme. Blank without a code."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._rows: list[bytes] | None = None  # the modules with their quiet zone, 1 = black
        self._image: QImage | None = None  # one pixel per device pixel, for the current size
        self._count = 0  # modules per side, kept after `clear` so that the panel does not jump
        self._module = 0  # device pixels per module
        self.setAccessibleName("QR code to pair the phone")

    def set_text(self, text: str) -> None:
        qr = segno.make(text, error="m", boost_error=False, micro=False)
        self._rows = [bytes(row) for row in qr.matrix_iter(scale=1, border=QUIET)]
        self._count = len(self._rows)
        self._image = None
        self.update()

    def clear(self) -> None:
        self._rows = self._image = None
        self.update()

    def has_code(self) -> bool:
        return self._rows is not None

    def _modules_for(self, room: float) -> int:
        """Device pixels per module for a code at most `room` px wide, and never larger than full size."""
        ratio = self.devicePixelRatioF()
        at_100 = math.ceil(CODE_W / self._count)
        # The same size on a scaled display, as near as whole pixels allow without going under CODE_W.
        full = max(math.ceil(CODE_W * ratio / self._count), math.floor(at_100 * ratio))
        return max(1, min(full, math.floor(room * ratio / self._count + 1e-6)))

    def side_for(self, room: float) -> float:
        return self._modules_for(room) * self._count / self.devicePixelRatioF()

    def fit(self, room: float) -> None:
        module = self._modules_for(room)
        if module != self._module:
            self._module = module
            self._image = None
            self.update()
        side = math.ceil(self.side_for(room) - 1e-6)
        self.setFixedSize(side, side)

    def _draw(self) -> QImage:
        k = self._module
        image = QImage(self._count * k, self._count * k, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        p = QPainter(image)
        for y, row in enumerate(self._rows):
            for x, black in enumerate(row):
                if black:
                    p.fillRect(x * k, y * k, k, k, Qt.GlobalColor.black)
        p.end()
        return image

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        if self._rows is None:
            p.fillRect(self.rect(), qcolor("raised"))
            return
        if self._image is None:
            self._image = self._draw()
        ratio = p.device().devicePixelRatioF()
        self._image.setDevicePixelRatio(ratio)
        # On a scaled display the widget can start between two pixels: move the code onto the nearest one.
        at = p.deviceTransform().map(QPointF(0, 0))
        p.drawImage(QPointF((round(at.x()) - at.x()) / ratio, (round(at.y()) - at.y()) / ratio), self._image)


class Countdown(QWidget):
    """A thin line that gets shorter: how much of the code's time is left."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.fraction = 0.0
        self.setFixedHeight(2)

    def set_fraction(self, fraction: float) -> None:
        self.fraction = min(1.0, max(0.0, fraction))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), qcolor("raised_selected"))
        p.fillRect(QRectF(0, 0, self.width() * self.fraction, self.height()), qcolor("accent"))


class NameLabel(QLabel):
    """One line of plain text, elided to the width it gets; the tooltip has all of it."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._full = ""

    def set_name(self, name: str) -> None:
        self._full = _plain_name(name) or "Your phone"
        self.setAccessibleName(self._full)
        self._elide()

    def _elide(self) -> None:
        self.ensurePolished()
        text = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, self.width())
        if text != self.text():
            self.setText(text)
            # Qt guesses whether a tooltip is rich text: say that it is, and escape the name.
            self.setToolTip(f"<qt>{escape(self._full, quote=False)}</qt>" if text != self._full else "")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class PairPanel(QFrame):
    """Hidden until a `show_*`; the owner gives it its geometry (normally the whole preview). Cancel and
    Escape hide it. Every button that starts something shows "Waiting for the phone." until the next `show_*`."""

    cancelled = Signal()
    digits_wanted = Signal()  # "Can't scan? Compare numbers"
    qr_wanted = Signal()  # back to the QR code
    confirmed = Signal()  # "They match"
    pair_again = Signal()  # from the changed-phone message, or a problem shown with again=True
    expired = Signal()  # the code's time is over: show_qr with a new one

    LIFE_S = 120.0  # how long a code is valid

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        set_props(self, role="card")
        self.setAccessibleName("Pair a phone")
        # The preview under the panel takes clicks (focus) and has a cross cursor.
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._state = ""
        self._deadline = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._tick)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)  # the stylesheet's border comes on top
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Tab goes through the buttons, which scrolls too
        outer.addWidget(self.scroll)
        page = QWidget()
        self.scroll.setWidget(page)
        self._page = QVBoxLayout(page)
        self._body = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._page.addStretch(1)
        self._page.addLayout(self._body)
        self._page.addStretch(1)

        self._code_box = QWidget()
        self._code_col = QVBoxLayout(self._code_box)
        self._code_col.setContentsMargins(0, 0, 0, 0)
        self.code = QrCode()
        self.countdown = Countdown()
        self._code_col.addWidget(self.code)
        self._code_col.addWidget(self.countdown)
        self._body.addWidget(self._code_box, 0, Qt.AlignmentFlag.AlignCenter)

        self._words = QWidget()
        words = QVBoxLayout(self._words)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(0)
        self._body.addWidget(self._words, 0, Qt.AlignmentFlag.AlignCenter)
        self._head = QWidget()
        head = QHBoxLayout(self._head)
        head.setContentsMargins(0, 0, 0, SPACE["s"])
        head.setSpacing(SPACE["s"])
        self._dot = set_props(QLabel(), role="dot")
        self._eyebrow = set_props(QLabel(), role="eyebrow")
        head.addWidget(self._dot)
        head.addWidget(self._eyebrow, 1)
        words.addWidget(self._head)
        self.name_label = set_props(NameLabel(), role="title")
        words.addWidget(self.name_label)
        self.digits_label = set_props(QLabel(), role="digits")
        self.digits_label.setContentsMargins(0, SPACE["s"], 0, 0)
        words.addWidget(self.digits_label)
        self._gap = QWidget()
        self._gap.setFixedHeight(SPACE["s"])
        words.addWidget(self._gap)
        self.text_label = QLabel()
        self.text_label.setWordWrap(True)
        words.addWidget(self.text_label)
        self.time_label = set_props(mono(QLabel()), role="hint")
        self.time_label.setContentsMargins(0, SPACE["s"], 0, 0)
        words.addWidget(self.time_label)
        for label in (self._dot, self._eyebrow, self.digits_label, self.text_label, self.time_label):
            label.setTextFormat(Qt.TextFormat.PlainText)

        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(SPACE["s"])
        self.match_button = set_props(QPushButton("They match"), role="primary")
        self.match_button.clicked.connect(self._match)
        self.again_button = QPushButton("Pair again")
        self.again_button.clicked.connect(lambda: self._ask(self.pair_again))
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self._cancel)
        self.compare_button = set_props(QPushButton("Can't scan? Compare numbers"), role="quiet")
        self.compare_button.clicked.connect(lambda: self._ask(self.digits_wanted))
        self.scan_button = set_props(QPushButton("Scan the code"), role="quiet")
        self.scan_button.clicked.connect(lambda: self._ask(self.qr_wanted))
        for button in (self.match_button, self.again_button, self.cancel_button):
            self._buttons.addWidget(button)
        self._buttons.addStretch(1)
        self._buttons.addWidget(self.compare_button)
        self._buttons.addWidget(self.scan_button)
        words.addLayout(self._buttons)
        order = [self.match_button, self.again_button, self.cancel_button, self.compare_button, self.scan_button]
        for button in order:
            button.setAutoDefault(False)  # inside a dialog Enter would press it
        for first, then in zip(order, order[1:]):
            QWidget.setTabOrder(first, then)
        self.hide()

    # -- what to show

    def show_qr(self, text: str, phone_name: str) -> None:
        self._change("qr", "Pair", SCAN, name=phone_name, buttons=(self.compare_button,), code=text)

    def show_digits(self, digits: str, phone_name: str) -> None:
        self._change("digits", "Compare the numbers", COMPARE, name=phone_name, digits=digits,
                     buttons=(self.match_button, self.scan_button))

    def show_waiting(self, text: str) -> None:
        self._change("waiting", "Pair", text, tone="wait")

    def show_problem(self, text: str, again: bool = False) -> None:
        self._change("problem", "Not paired", text, tone="error", close="Close",
                     buttons=(self.again_button,) if again else ())

    def show_changed_phone(self, phone_name: str) -> None:
        self._change("changed", "Different phone", CHANGED, name=phone_name, tone="error",
                     buttons=(self.again_button,))

    def _change(self, state: str, eyebrow: str, text: str, *, name: str | None = None, digits: str = "",
                code: str | None = None, tone: str = "", close: str = "Cancel",
                buttons: tuple[QPushButton, ...] = ()) -> None:
        # A new code must not take the focus from another field of the window.
        at = self.window().focusWidget()
        focus = self.isHidden() or at is None or self.isAncestorOf(at)
        self._forget()
        self._state = state
        self._eyebrow.setText(eyebrow)
        self._dot.setVisible(bool(tone))
        set_props(self._dot, tone=tone)
        self._head.setVisible(True)
        self.name_label.setVisible(name is not None)
        self.name_label.set_name(name or "")
        self.digits_label.setVisible(bool(digits))
        self.digits_label.setText(f"{digits[:3]} {digits[3:]}" if digits else "")
        self.digits_label.setAccessibleName(" ".join(digits))
        self.text_label.setText(text)
        self.cancel_button.setText(close)
        self.match_button.setEnabled(True)
        if focus:
            # Before the old buttons go: Qt would move the focus on, perhaps to "They match".
            self.cancel_button.setFocus()
        for button in (self.match_button, self.again_button, self.compare_button, self.scan_button):
            button.setVisible(button in buttons)
        self._code_box.setVisible(code is not None)
        self.time_label.setVisible(code is not None)
        if code is not None:
            self.code.set_text(code)
            self._deadline = time.monotonic() + self.LIFE_S
            self._tick()
            self._timer.start()
        self._fit()
        self.show()
        self.raise_()

    def _forget(self) -> None:
        self._timer.stop()
        self.code.clear()
        self.digits_label.clear()
        self.digits_label.setAccessibleName("")

    # -- the user's choices; the signal comes last, because its handler may show the next state at once

    def _ask(self, signal) -> None:
        self.show_waiting(WAIT)
        signal.emit()

    def _match(self) -> None:
        self.match_button.setEnabled(False)
        self.scan_button.hide()
        self.text_label.setText(CONFIRMED)
        self._fit()
        self.cancel_button.setFocus()
        self.confirmed.emit()

    def _cancel(self) -> None:
        self.hide()
        self.cancelled.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
        elif event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):  # Enter does nothing, here or below
            super().keyPressEvent(event)

    # -- the code's time

    def _tick(self) -> None:
        left = self._deadline - time.monotonic()
        if left <= 0:
            self._expire()
            return
        self.countdown.set_fraction(left / self.LIFE_S)
        seconds = math.ceil(left)
        self.time_label.setText(f"New code in {seconds // 60}:{seconds % 60:02d}")

    def _expire(self) -> None:
        if self._state != "qr":
            return
        self._forget()
        self.countdown.set_fraction(0)
        self.text_label.setText(RENEW)
        self.time_label.setText("")
        self._fit()
        self.expired.emit()

    def _ask_if_blank(self) -> None:
        if not self.code.has_code():  # the owner may have given a new one already
            self._expire()

    def _hidden(self, spontaneous: bool) -> None:
        if spontaneous:
            return  # the window is minimised: the code is still valid when it comes back
        if self.isHidden():
            self._forget()
            self._state = ""
        else:  # only the window went, to the tray: its code goes, the digits may stay
            self._timer.stop()
            self.code.clear()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._hidden(event.spontaneous())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit()
        if self._state == "qr" and not self.code.has_code():
            QTimer.singleShot(0, self._ask_if_blank)  # back from the tray

    # -- layout

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._fit()
        return super().event(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _size_words(self, width: int) -> None:
        # Both sides fixed: centred in the layout, a wrapped text would get the height of another width.
        self._words.setFixedSize(width, self._words_height(width))

    def _words_height(self, width: int) -> int:
        lay = self._words.layout()
        lay.invalidate()
        return lay.totalHeightForWidth(width)

    def _arrange(self, beside: bool, compact: bool) -> None:
        """Text beside or below the code; compact leaves only the sentence and small buttons."""
        qr = self._state == "qr"
        margin = SPACE["xs"] if compact else SPACE["xxl"]
        self._page.setContentsMargins(margin, margin, margin, margin)
        self._body.setDirection(QBoxLayout.Direction.LeftToRight if beside else QBoxLayout.Direction.TopToBottom)
        self._body.setSpacing(SPACE["xs"] if compact and not beside else SPACE["xxl"] if beside else SPACE["l"])
        self._code_col.setSpacing(0 if compact else SPACE["s"])
        full = beside or not compact
        self.text_label.setContentsMargins(0 if full else SPACE["s"], 0, 0, 0)  # in line with the small buttons
        self._buttons.setContentsMargins(0, SPACE["xl"] if full else SPACE["xs"], 0, 0)
        if qr:
            self._head.setVisible(full)
            self.name_label.setVisible(full)
            self._gap.setVisible(full)
            self.time_label.setVisible(full)
        else:
            self._gap.setVisible(True)
        role = None if full else "quiet"
        if self.cancel_button.property("role") != role:
            set_props(self.cancel_button, role=role)

    def _fit(self) -> None:
        """The largest code that fits, up to its full size, with all the words visible if possible."""
        if not self._state:
            return
        for w in self._words.findChildren(QWidget):
            w.ensurePolished()  # sizes before the first show
        self.ensurePolished()
        width, height = self.contentsRect().width(), self.contentsRect().height()
        if self._state != "qr":
            self._arrange(beside=False, compact=False)
            self._size_words(max(1, min(MESSAGE_W, width - 2 * SPACE["xxl"])))
            return
        best = (0.0, 0.0, False, False)  # side, room, beside, compact
        full = self.code.side_for(2 * CODE_W)
        for compact in (False, True):
            for beside in (True, False):
                self._arrange(beside, compact)
                wide, high = self._room(beside, compact, width, height)
                side = self.code.side_for(max(0, min(wide, high)))
                if side <= min(wide, high) and side > best[0]:
                    best = (side, min(wide, high), beside, compact)
            if best[0] >= full:
                break
        side, room, beside, compact = best
        if side < min(SMALL_W, full):  # too small to scan: a larger code, and the words scroll
            beside, compact = False, True
            width -= SCROLLBAR
            room = min(width, height) - 2 * SPACE["xs"] - self.countdown.height()
        self._arrange(beside, compact)
        self.code.fit(max(0, room))
        self.countdown.setFixedWidth(self.code.width())
        below = max(self.code.width(), min(CODE_W, width - 2 * SPACE["xs" if compact else "xxl"]))
        self._size_words(WORDS_W if beside else below)

    def _room(self, beside: bool, compact: bool, width: int, height: int) -> tuple[int, int]:
        margin = SPACE["xs"] if compact else SPACE["xxl"]
        line = self.countdown.height() + self._code_col.spacing()
        wide, high = width - 2 * margin, height - 2 * margin - line
        if beside:
            return wide - WORDS_W - self._body.spacing(), high
        # The words are at least this wide; a line more or less would change their height.
        return wide, high - self._body.spacing() - self._words_height(max(1, min(CODE_W, wide)))
