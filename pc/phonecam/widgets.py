"""Pixe11 building blocks: a card with a numbered index label, and a segmented control."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .theme import COLORS, MOTION, SPACE, set_props, tinted_icon

QWIDGETSIZE_MAX = 16777215


# card key -> section icon (a Lucide line icon, theme.LUCIDE, tinted with the accent)
CARD_ICONS = {"source": "source", "virtual_camera": "vcam", "stream": "stream",
              "camera_output": "output", "looks_lut": "looks", "effects": "effects",
              "overlays": "overlays"}


class Card(QWidget):
    """`01  SOURCE  −` index label over a surface card; put content in `body` (a QVBoxLayout).
    Clicking the tab collapses or expands the card with a short height animation."""

    toggled = Signal(bool)  # True = expanded; emitted on user clicks and set_expanded changes

    def __init__(self, index: int, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.index = index
        self.title = title
        self._expanded = True
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.tab = set_props(QPushButton(), role="tab", expanded=True)
        self.tab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tab.clicked.connect(lambda: self.set_expanded(not self._expanded))
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(SPACE["xs"], 0, 0, SPACE["xs"])
        tab_row.addWidget(self.tab)
        tab_row.addStretch(1)
        self.refresh_icon()
        outer.addLayout(tab_row)
        self.frame = set_props(QFrame(), role="card")
        outer.addWidget(self.frame)
        self.body = QVBoxLayout(self.frame)
        self.body.setContentsMargins(SPACE["l"], SPACE["m"], SPACE["l"], SPACE["l"])
        self.body.setSpacing(SPACE["s"])
        self._anim = QPropertyAnimation(self.frame, b"maximumHeight", self)
        self._anim.setDuration(MOTION["enter"])
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._settle)
        self._update_tab()

    @property
    def key(self) -> str:
        """Stable settings key, e.g. `virtual_camera`."""
        return "_".join(self.title.lower().replace("&", " ").split())

    def refresh_icon(self) -> None:
        """The card's section icon in the current accent (call again after the accent changes)."""
        name = CARD_ICONS.get(self.key)
        if name:
            pix = tinted_icon(name, COLORS["accent_text"], size=14)
            if not pix.isNull():
                self.tab.setIcon(QIcon(pix))
                self.tab.setIconSize(QSize(14, 14))

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, on: bool, animate: bool = True) -> None:
        on = bool(on)
        if on == self._expanded:
            return
        self._expanded = on
        self._update_tab()
        self._anim.stop()
        if animate and self.isVisible():
            start = self.frame.height() if self.frame.isVisible() else 0
            self.frame.setMaximumHeight(start)
            self.frame.show()
            self._anim.setStartValue(start)
            self._anim.setEndValue(self.frame.sizeHint().height() if on else 0)
            self._anim.start()
        else:
            self._settle()
        self.toggled.emit(on)

    def _settle(self) -> None:
        self.frame.setMaximumHeight(QWIDGETSIZE_MAX)
        self.frame.setVisible(self._expanded)

    def _update_tab(self) -> None:
        title = self.title.replace("&", "&&")  # a single & would be a shortcut marker
        self.tab.setText(f"{self.index:02d}  {title}  {'−' if self._expanded else '+'}")
        self.tab.setToolTip("Collapse" if self._expanded else "Expand")
        set_props(self.tab, expanded=self._expanded)

    def add(self, item: QWidget | QLayout) -> None:
        if isinstance(item, QLayout):
            self.body.addLayout(item)
        else:
            self.body.addWidget(item)


class _Item:
    """One segment's own enabled flag (independent of the whole control being disabled), so
    `model().item(i).isEnabled()` answers like a QComboBox item does."""

    def __init__(self, button: QPushButton):
        self._button = button
        self._enabled = True

    def isEnabled(self) -> bool:
        return self._enabled

    def setEnabled(self, on: bool) -> None:
        self._enabled = bool(on)
        self._button.setEnabled(self._enabled)


class Segmented(QFrame):
    """A segmented control for 2-4 options with the subset of the QComboBox API PhoneCam uses
    (addItem, count, itemData, itemText, currentIndex/Data/Text, setCurrentIndex, findData,
    findText, model().item(i).isEnabled/setEnabled, currentIndexChanged)."""

    currentIndexChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        set_props(self, role="segmented")
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(3, 3, 3, 3)
        self._row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self._on_clicked)
        self._items: list[_Item] = []
        self._texts: list[str] = []
        self._data: list[object] = []
        self._current = -1

    # -- QComboBox-like API ----------------------------------------------

    def addItem(self, text: str, data: object = None) -> None:
        b = set_props(QPushButton(text), segment=True)
        b.setCheckable(True)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        i = len(self._items)
        self._group.addButton(b, i)
        self._row.addWidget(b, 1)
        self._items.append(_Item(b))
        self._texts.append(text)
        self._data.append(data)
        if self._current < 0:
            self.setCurrentIndex(0)

    def count(self) -> int:
        return len(self._items)

    def itemData(self, i: int) -> object:
        return self._data[i] if 0 <= i < len(self._data) else None

    def itemText(self, i: int) -> str:
        return self._texts[i] if 0 <= i < len(self._texts) else ""

    def currentIndex(self) -> int:
        return self._current

    def currentData(self) -> object:
        return self.itemData(self._current)

    def currentText(self) -> str:
        return self.itemText(self._current)

    def findData(self, data: object) -> int:
        return next((i for i, d in enumerate(self._data) if d == data), -1)

    def findText(self, text: str, flags: Qt.MatchFlag = Qt.MatchFlag.MatchExactly) -> int:
        starts = bool(flags & Qt.MatchFlag.MatchStartsWith)
        return next((i for i, t in enumerate(self._texts) if (t.startswith(text) if starts else t == text)), -1)

    def model(self) -> Segmented:
        return self

    def item(self, i: int) -> _Item:
        return self._items[i]

    def setCurrentIndex(self, i: int) -> None:
        if not -1 <= i < len(self._items):
            return
        if i >= 0:
            self._group.button(i).setChecked(True)
        else:
            b = self._group.checkedButton()
            if b is not None:
                self._group.setExclusive(False)
                b.setChecked(False)
                self._group.setExclusive(True)
        if i != self._current:
            self._current = i
            self.currentIndexChanged.emit(i)

    def _on_clicked(self, i: int) -> None:
        self.setCurrentIndex(i)
