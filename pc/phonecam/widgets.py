"""Epoch building blocks: a card with an index tab, and a segmented control."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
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

from .theme import SPACE, set_props


class Card(QWidget):
    """`01` index tab over a surface card with a title; put content in `body` (a QVBoxLayout)."""

    def __init__(self, index: int, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.tab = set_props(QLabel(f"{index:02d}"), role="tab")
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(SPACE["xxl"], 0, 0, 0)
        tab_row.addWidget(self.tab)
        tab_row.addStretch(1)
        outer.addLayout(tab_row)
        self.frame = set_props(QFrame(), role="card")
        outer.addWidget(self.frame)
        self.body = QVBoxLayout(self.frame)
        self.body.setContentsMargins(SPACE["l"], SPACE["m"], SPACE["l"], SPACE["l"])
        self.body.setSpacing(SPACE["s"])
        self.title = set_props(QLabel(title), role="title")
        self.body.addWidget(self.title)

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
