"""The settings popup behind the gear at the bottom-right: accent colour, Midnight/Light, usage history,
where photos and videos are saved, updates."""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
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

from .theme import (ASSETS_DIR, COLORS, DEFAULT_ACCENT, LEGACY_ACCENT, THEME_NAMES, mono,
                    normalise_accent, set_props)
from .usage import Session, format_duration
from .version import __version__
from .widgets import Segmented

# Swatches: the default red first; "Custom..." opens a colour dialog for any other colour.
ACCENTS = [
    ("Cobalt", DEFAULT_ACCENT),
    ("Electric", "#55bdf5"),
    ("Red", LEGACY_ACCENT),
    ("Orange", "#ff7a1a"),
    ("Amber", "#f5b82c"),
    ("Green", "#3fbf6a"),
    ("Teal", "#1fb5ad"),
    ("Violet", "#8b5cf6"),
    ("Pink", "#ec4899"),
]


def session_line(s: Session) -> str:
    when = time.strftime("%d %b %H:%M", time.localtime(s.start))
    return f"{when}  ·  {s.kind}  ·  {format_duration(s.seconds)}"


class SettingsPanel(QFrame):
    """A popup frame; `popup_at` shows it above a point (the gear's top-right corner)."""

    theme_changed = Signal(str)       # "dark" / "light"
    accent_changed = Signal(str)      # "#rrggbb"
    clear_history = Signal()
    check_updates_now = Signal()
    auto_updates_changed = Signal(bool)
    close_to_tray_changed = Signal(bool)
    allow_old_changed = Signal(bool)
    choose_capture_dir = Signal(str)  # "photos" / "videos": the window asks for a folder
    open_capture_dir = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup)
        set_props(self, role="card")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        mark = QLabel()
        pix = QPixmap(str(ASSETS_DIR / "pixe11-mark.png")).scaledToHeight(56, Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(2.0)  # 28 px, sharp on HiDPI
        mark.setPixmap(pix)
        head.addWidget(mark)
        head.addWidget(set_props(QLabel("Settings"), role="title"), 1)
        lay.addLayout(head)

        lay.addWidget(set_props(QLabel("Theme"), role="section"))
        self.theme_seg = Segmented()
        for mode in ("dark", "light"):
            self.theme_seg.addItem(THEME_NAMES[mode], mode)
        self.theme_seg.currentIndexChanged.connect(lambda _i: self.theme_changed.emit(self.theme_seg.currentData()))
        lay.addWidget(self.theme_seg)

        lay.addWidget(set_props(QLabel("Accent colour"), role="section"))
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
            grid.addWidget(b, i // 5, i % 5)
        lay.addLayout(grid)
        row = QHBoxLayout()
        self.custom_button = QPushButton("Custom...")
        self.custom_button.clicked.connect(self._choose_custom)
        row.addWidget(self.custom_button)
        self.accent_label = mono(QLabel())
        row.addWidget(self.accent_label, 1)
        lay.addLayout(row)

        lay.addWidget(set_props(QLabel("Usage · camera, mic or both in use"), role="section"))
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

        lay.addWidget(set_props(QLabel("Photos & videos · saved to"), role="section"))
        self.capture_rows: dict[str, QLabel] = {}
        for kind, label in (("photos", "Photos"), ("videos", "Videos")):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(QLabel(label), 1)
            path = set_props(mono(QLabel()), role="hint")
            path.setTextFormat(Qt.TextFormat.PlainText)
            path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            change = QPushButton("Change...")
            change.setToolTip(f"Pick the folder {label.lower()} are saved to")
            change.clicked.connect(lambda _c=False, kind=kind: self.choose_capture_dir.emit(kind))
            row.addWidget(change)
            show = QPushButton("Open")
            show.setToolTip("Open this folder")
            show.clicked.connect(lambda _c=False, kind=kind: self.open_capture_dir.emit(kind))
            row.addWidget(show)
            lay.addLayout(row)
            lay.addWidget(path)
            self.capture_rows[kind] = path

        lay.addWidget(set_props(QLabel("Window"), role="section"))
        self.close_to_tray = QCheckBox("Closing hides Pixe11 in the system tray")
        self.close_to_tray.setToolTip("The camera and mic keep running. Quit from the tray icon's menu.")
        self.close_to_tray.toggled.connect(self.close_to_tray_changed.emit)
        lay.addWidget(self.close_to_tray)

        lay.addWidget(set_props(QLabel("Phone connection"), role="section"))
        self.allow_old = QCheckBox("Allow old versions (not encrypted)")
        self.allow_old.setToolTip("For a phone with Pixe11 0.5 or older, with its 4-digit code. Others on the network\n"
                                  "can then see and hear the stream. A paired phone always stays encrypted.")
        self.allow_old.toggled.connect(self.allow_old_changed.emit)
        lay.addWidget(self.allow_old)

        lay.addWidget(set_props(QLabel(f"Updates · you have {__version__}"), role="section"))
        self.auto_updates = QCheckBox("Check for updates automatically")
        self.auto_updates.setChecked(True)
        self.auto_updates.toggled.connect(self.auto_updates_changed.emit)
        lay.addWidget(self.auto_updates)
        row = QHBoxLayout()
        self.update_status = set_props(QLabel(), role="hint")
        self.update_status.setWordWrap(True)
        self.update_status.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.update_status, 1)
        self.check_button = QPushButton("Check now")
        self.check_button.clicked.connect(self.check_updates_now.emit)
        row.addWidget(self.check_button)
        lay.addLayout(row)
        self._accent = DEFAULT_ACCENT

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

    def set_updates(self, auto: bool, status: str) -> None:
        """The auto-check switch (without emitting) and the last check's result."""
        self.auto_updates.blockSignals(True)
        self.auto_updates.setChecked(auto)
        self.auto_updates.blockSignals(False)
        self.update_status.setText(status or "Not checked yet")

    def set_capture_dirs(self, photos: str, videos: str) -> None:
        """Show the two folders, the start of a long path elided (the end says the most)."""
        for kind, folder in (("photos", photos), ("videos", videos)):
            label = self.capture_rows[kind]
            label.setToolTip(folder)
            label.setText(label.fontMetrics().elidedText(folder, Qt.TextElideMode.ElideLeft, 300))

    def set_close_to_tray(self, on: bool) -> None:
        self.close_to_tray.blockSignals(True)
        self.close_to_tray.setChecked(on)
        self.close_to_tray.blockSignals(False)

    def set_allow_old(self, on: bool) -> None:
        self.allow_old.blockSignals(True)
        self.allow_old.setChecked(on)
        self.allow_old.blockSignals(False)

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
