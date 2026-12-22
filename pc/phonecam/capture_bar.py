"""The Photo and Record buttons centred under the preview, like a phone camera app (capture.py does the work).

Photo: a round shutter with the camera icon. Record: a round button with a red dot that turns into a red
stop square while recording, with the running time beside it. Under them, the last saved file and a button
that opens its folder.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import theme
from .theme import mono, qcolor, set_props
from .usage import format_duration


class RoundButton(QAbstractButton):
    """A round button painted from theme tokens; `kind` is "photo" or "record"."""

    def __init__(self, kind: str, diameter: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = kind
        self.recording = False
        self.setFixedSize(diameter, diameter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        return self.size()

    def set_recording(self, on: bool) -> None:
        self.recording = bool(on)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.4)
        d = self.width()
        ring = QRectF(1.5, 1.5, d - 3, d - 3)
        bg = "raised_selected" if self.isDown() else "raised_hover" if self.underMouse() and self.isEnabled() else "raised"
        edge = "accent" if self.hasFocus() else "danger" if self.recording else "border_strong"
        p.setPen(QPen(qcolor(edge), 1.5))
        p.setBrush(qcolor(bg))
        p.drawEllipse(ring)
        c = QPointF(d / 2, d / 2)
        if self.kind == "photo":
            s = int(d * 0.46)
            icon = theme.tinted_icon("photo", theme.COLORS["text"], size=s)
            if not icon.isNull():
                p.drawPixmap(QRectF(c.x() - s / 2, c.y() - s / 2, s, s), icon, QRectF(icon.rect()))
        elif self.recording:  # stop: a red rounded square
            s = d * 0.32
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor("danger"))
            p.drawRoundedRect(QRectF(c.x() - s / 2, c.y() - s / 2, s, s), 3, 3)
        else:  # record: a red dot
            r = d * 0.22
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor("danger"))
            p.drawEllipse(c, r, r)
        p.end()


class CaptureBar(QWidget):
    photo_clicked = Signal()
    record_clicked = Signal()
    open_folder = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addStretch(1)
        row.addSpacing(56 + 16)  # as wide as the time label on the right, so the buttons stay centred
        self.photo_button = RoundButton("photo", 44)
        self.photo_button.setToolTip("Take a photo of the camera output (F9)")
        self.photo_button.setAccessibleName("Take photo")
        self.photo_button.clicked.connect(self.photo_clicked.emit)
        row.addWidget(self.photo_button)
        self.record_button = RoundButton("record", 52)
        self.record_button.setAccessibleName("Start recording")
        self.record_button.clicked.connect(self.record_clicked.emit)
        row.addWidget(self.record_button)
        self.time_label = mono(QLabel("00:00"))
        self.time_label.setFixedWidth(56)
        row.addWidget(self.time_label)
        row.addStretch(1)
        lay.addLayout(row)
        info = QHBoxLayout()
        info.setSpacing(8)
        info.addStretch(1)
        self.saved_label = set_props(QLabel(), role="hint")
        self.saved_label.setTextFormat(Qt.TextFormat.PlainText)
        info.addWidget(self.saved_label)
        self.open_button = QPushButton("Open folder")
        self.open_button.setToolTip("Open the folder of the last photo or video")
        self.open_button.clicked.connect(self.open_folder.emit)
        self.open_button.hide()
        info.addWidget(self.open_button)
        info.addStretch(1)
        lay.addLayout(info)
        self.set_recording(False)
        self.set_available(False)

    def set_available(self, on: bool) -> None:
        """Video is flowing: a photo or a new recording can start (a running recording can always stop)."""
        self.photo_button.setEnabled(on)
        self.record_button.setEnabled(on or self.record_button.recording)

    def set_recording(self, on: bool, seconds: float = 0.0) -> None:
        self.record_button.set_recording(on)
        self.record_button.setEnabled(on or self.photo_button.isEnabled())
        self.record_button.setToolTip("Stop recording (F10)" if on else "Record the camera output to a video (F10)")
        self.record_button.setAccessibleName("Stop recording" if on else "Start recording")
        self.time_label.setText(format_duration(seconds) if on else "")
        set_props(self.time_label, role="error" if on else "")

    def show_saved(self, text: str, error: bool = False, openable: bool = False) -> None:
        """A line under the buttons; `openable` (there is a file to see, also after an error) shows Open folder."""
        set_props(self.saved_label, role="error" if error else "hint")
        self.saved_label.setText(text)
        self.open_button.setVisible(openable)

    def refresh_art(self) -> None:
        self.photo_button.update()
        self.record_button.update()
