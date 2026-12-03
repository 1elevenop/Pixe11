"""The settings popup behind the gear at the bottom-right: accent colour, Dark/Light, usage history."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .theme import ASSETS_DIR, COLORS, DEFAULT_ACCENT, accent_logo, glow, mono, normalise_accent, set_props
from .usage import Session, format_duration
from .widgets import Segmented

# Swatches: the default red first; "Custom..." opens a colour dialog for any other colour.
ACCENTS = [
    ("Red", DEFAULT_ACCENT),
    ("Orange", "#ff7a1a"),
    ("Amber", "#f5b82c"),
    ("Green", "#3fbf6a"),
    ("Teal", "#1fb5ad"),
    ("Blue", "#3d7bff"),
    ("Violet", "#8b5cf6"),
    ("Pink", "#ec4899"),
]


def gear_icon(colour: QColor, size: int = 18) -> QIcon:
    """A settings gear drawn in `colour` (no icon font needed), for the status bar button."""
    scale = 3  # drawn large, shown small: smooth edges
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(colour)
    c = size * scale / 2
    outer, inner, hole = c * 0.95, c * 0.70, c * 0.30
    path = QPainterPath()
    teeth = 8
    for i in range(teeth * 2):  # a tooth every 45 degrees: alternate outer / inner radius
        r = outer if i % 2 == 0 else inner
        for k in (-0.5, 0.5):
            a = math.radians((i + 0.5 + k) * 180 / teeth)
            pt = QPointF(c + r * math.cos(a), c + r * math.sin(a))
            if i == 0 and k == -0.5:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
    path.closeSubpath()
    path.addEllipse(QPointF(c, c), hole, hole)  # odd-even fill leaves the centre open
    p.drawPath(path)
    p.end()
    px.setDevicePixelRatio(scale)
    return QIcon(px)


def session_line(s: Session) -> str:
    when = time.strftime("%d %b %H:%M", time.localtime(s.start))
    return f"{when}  ·  {s.kind}  ·  {format_duration(s.seconds)}"


class SettingsPanel(QFrame):
    """A popup frame; `popup_at` shows it above a point (the gear's top-right corner)."""

    theme_changed = Signal(str)       # "dark" / "light"
    accent_changed = Signal(str)      # "#rrggbb"
    clear_history = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup)
        set_props(self, role="card")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        self._mark = QLabel()
        head.addWidget(glow(self._mark, radius=14, strength=150))
        head.addWidget(set_props(QLabel("Settings"), role="title"), 1)
        lay.addLayout(head)

        lay.addWidget(QLabel("Theme"))
        self.theme_seg = Segmented()
        self.theme_seg.addItem("Dark", "dark")
        self.theme_seg.addItem("Light", "light")
        self.theme_seg.currentIndexChanged.connect(lambda _i: self.theme_changed.emit(self.theme_seg.currentData()))
        lay.addWidget(self.theme_seg)

        lay.addWidget(QLabel("Accent colour"))
        grid = QGridLayout()
        grid.setSpacing(8)
        self._swatches = QButtonGroup(self)
        self._swatches.setExclusive(True)
        for i, (name, colour) in enumerate(ACCENTS):
            b = QPushButton()
            b.setCheckable(True)
            b.setFixedSize(28, 28)
            b.setToolTip(name)
            b.setAccessibleName(f"Accent {name}")
            b.setProperty("accent", colour)
            b.setStyleSheet(self._swatch_qss(colour))
            b.clicked.connect(lambda _c=False, colour=colour: self._pick(colour))
            self._swatches.addButton(b, i)
            grid.addWidget(b, 0, i)
        lay.addLayout(grid)
        row = QHBoxLayout()
        self.custom_button = QPushButton("Custom...")
        self.custom_button.clicked.connect(self._choose_custom)
        row.addWidget(self.custom_button)
        self.accent_label = mono(QLabel())
        row.addWidget(self.accent_label, 1)
        lay.addLayout(row)

        lay.addWidget(QLabel("Usage (camera, mic or both in use)"))
        self.usage_now = mono(QLabel())
        lay.addWidget(self.usage_now)
        self.history_list = QListWidget()
        self.history_list.setMinimumHeight(160)
        lay.addWidget(self.history_list)
        foot = QHBoxLayout()
        self.history_count = set_props(QLabel(), role="hint")
        foot.addWidget(self.history_count, 1)
        clear = QPushButton("Clear history")
        clear.clicked.connect(self.clear_history.emit)
        foot.addWidget(clear)
        lay.addLayout(foot)
        self._accent = DEFAULT_ACCENT
        self.refresh_art()

    def refresh_art(self) -> None:
        """The small mark with its X1X in the current accent."""
        img = accent_logo(ASSETS_DIR / "eyex1-mark.png")
        if not img.isNull():
            pix = QPixmap.fromImage(img).scaledToHeight(56, Qt.TransformationMode.SmoothTransformation)
            pix.setDevicePixelRatio(2.0)  # 28 px, sharp on HiDPI
            self._mark.setPixmap(pix)

    @staticmethod
    def _swatch_qss(colour: str) -> str:
        # sizes in the QSS: a stylesheet min-height would otherwise override setFixedSize
        return (f"QPushButton {{ background: {colour}; border: 2px solid transparent; border-radius: 14px;"
                f" padding: 0; min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; }}"
                f" QPushButton:checked, QPushButton:focus {{ border-color: {COLORS['text']}; }}")

    def set_state(self, mode: str, accent: str) -> None:
        """Show the current theme and accent without emitting."""
        self.theme_seg.blockSignals(True)
        self.theme_seg.setCurrentIndex(max(0, self.theme_seg.findData(mode)))
        self.theme_seg.blockSignals(False)
        self._accent = normalise_accent(accent)
        self.accent_label.setText(self._accent)
        self._swatches.setExclusive(False)  # a custom colour selects no swatch
        for b in self._swatches.buttons():
            b.setChecked(b.property("accent") == self._accent)
            b.setStyleSheet(self._swatch_qss(b.property("accent")))  # the ring follows the theme's text colour
        self._swatches.setExclusive(True)

    def set_usage(self, running: str, history: list[Session]) -> None:
        self.usage_now.setText(running)
        self.history_list.clear()
        self.history_list.addItems([session_line(s) for s in history])
        self.history_count.setText(f"{len(history)} of the last 100 logged" if history else "Nothing logged yet")

    def _pick(self, colour: str) -> None:
        colour = normalise_accent(colour)
        if colour != self._accent:
            self.accent_changed.emit(colour)

    def _choose_custom(self) -> None:
        colour = QColorDialog.getColor(QColor(self._accent), self, "Accent colour")
        if colour.isValid():
            self._pick(colour.name())

    def popup_at(self, bottom_right: QPoint) -> None:
        """Show with the bottom-right corner at `bottom_right` (global coordinates), kept on screen."""
        self.adjustSize()
        pos = bottom_right - QPoint(self.width(), self.height())
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen is not None:
            pos.setX(max(screen.left(), min(pos.x(), screen.right() - self.width())))
            pos.setY(max(screen.top(), min(pos.y(), screen.bottom() - self.height())))
        self.move(pos)
        self.show()
