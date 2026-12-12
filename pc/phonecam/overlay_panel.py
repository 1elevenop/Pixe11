"""Card 07 Overlays (overlay.py): a list of layers on top of the camera picture, the first at the bottom.
Each row has a checkbox (show / hide); Add opens files, Remove, Up and Down change the list. The selected
layer's position (9 anchors), size, margin and opacity are below the list.

`changed(list[Layer])` fires for every change (sliders debounced); ui.py hands the list to the
OverlayStack and stores it (`overlays/layers`). Imported by controls.ControlPanel once controls.py is
loaded (it uses its SliderRow).
"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QWidget)

from . import overlay
from .controls import EFFECTS_DEBOUNCE_MS, SliderRow
from .overlay import ANCHORS, Layer
from .theme import set_props


class OverlayPanel(QObject):
    changed = Signal(list)

    def __init__(self, form: QFormLayout, parent: QWidget | None = None):
        super().__init__(parent)
        self._layers: list[Layer] = []
        self._loading = False
        self.list = QListWidget()
        self.list.setMaximumHeight(120)
        self.list.itemChanged.connect(self._on_item_changed)
        self.list.currentRowChanged.connect(lambda _r: self._show_selected())
        form.addRow(self.list)
        buttons = QWidget()
        row = QHBoxLayout(buttons)
        row.setContentsMargins(0, 0, 0, 0)
        self.add_button = QPushButton("Add...")
        self.add_button.setToolTip("Pictures (PNG, JPG, WebP), GIFs and videos; transparency is kept")
        self.add_button.clicked.connect(self._choose_files)
        self.remove_button, self.up_button, self.down_button = QPushButton("Remove"), QPushButton("Up"), QPushButton("Down")
        self.up_button.setToolTip("Draw it above the next layer")
        self.down_button.setToolTip("Draw it below the layer before")
        self.remove_button.clicked.connect(self._remove)
        self.up_button.clicked.connect(lambda: self._move(1))
        self.down_button.clicked.connect(lambda: self._move(-1))
        for b in (self.add_button, self.remove_button, self.up_button, self.down_button):
            row.addWidget(b)
        form.addRow(buttons)
        self.anchor = QComboBox()
        self.anchor.addItems(ANCHORS)
        self.anchor.currentIndexChanged.connect(lambda i: self._edit(anchor=max(0, i)))
        form.addRow("Position", self.anchor)
        self.size, self.margin, self.opacity = (SliderRow(debounce_ms=EFFECTS_DEBOUNCE_MS) for _ in range(3))
        self.size.configure(1, 100, 20, int, lambda v: f"{v}%")
        self.margin.configure(0, 25, 3, int, lambda v: f"{v}%")
        self.opacity.configure(0, 100, 100, int, lambda v: f"{v}%")
        self.size.changed.connect(lambda v: self._edit(size=int(v)))
        self.margin.changed.connect(lambda v: self._edit(margin=int(v)))
        self.opacity.changed.connect(lambda v: self._edit(opacity=int(v)))
        form.addRow("Size", self.size)
        form.addRow("Margin", self.margin)
        form.addRow("Opacity", self.opacity)
        self._form = form
        self.error = set_props(QLabel(""), role="error")
        self.error.setWordWrap(True)
        form.addRow(self.error)
        self._show_selected()
        self.set_errors({})

    # -- public ---------------------------------------------------------------

    def layers(self) -> list[Layer]:
        return list(self._layers)

    def set_layers(self, layers: list[Layer]) -> None:
        """Load a stored list without emitting `changed`."""
        self._layers = list(layers)
        self._refill(len(layers) - 1)  # the top layer selected (-1: none)

    def add_files(self, paths: list[str]) -> None:
        for p in paths:
            self._layers.append(Layer(p))
        if paths:
            self._refill(len(self._layers) - 1)
            self._emit()

    def set_errors(self, errors: dict[str, str]) -> None:
        """Files that could not be opened (overlay.OverlayStack.errors): said under the list."""
        text = "\n".join(errors[l.path] for l in self._layers if l.path in errors)
        self.error.setText(text)
        self._form.setRowVisible(self.error, bool(text))

    # -- internals -------------------------------------------------------------

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self.list, "Add overlays", "", overlay.FILE_FILTER)
        self.add_files(paths)

    def _row(self) -> int:
        """The selected layer's index in `_layers` (the list shows the top layer first)."""
        r = self.list.currentRow()
        return len(self._layers) - 1 - r if 0 <= r < len(self._layers) else -1

    def _refill(self, layer_index: int) -> None:
        self._loading = True
        try:
            self.list.clear()
            for layer in reversed(self._layers):  # the top layer first, as it is seen
                item = QListWidgetItem(layer.name)
                item.setToolTip(layer.path)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked)
                self.list.addItem(item)
            if layer_index >= 0:
                self.list.setCurrentRow(len(self._layers) - 1 - layer_index)
        finally:
            self._loading = False
        self._show_selected()

    def _show_selected(self) -> None:
        i = self._row()
        has = i >= 0
        for w in (self.remove_button, self.anchor, self.size, self.margin, self.opacity):
            w.setEnabled(has)
        self.up_button.setEnabled(has and i < len(self._layers) - 1)
        self.down_button.setEnabled(has and i > 0)
        if not has:
            return
        layer = self._layers[i]
        self._loading = True
        try:
            self.anchor.setCurrentIndex(layer.anchor)
            self.size.set_silently(layer.size)
            self.margin.set_silently(layer.margin)
            self.opacity.set_silently(layer.opacity)
        finally:
            self._loading = False

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        if self._loading:
            return
        i = len(self._layers) - 1 - self.list.row(item)
        visible = item.checkState() == Qt.CheckState.Checked
        if 0 <= i < len(self._layers) and self._layers[i].visible != visible:
            self._layers[i] = replace(self._layers[i], visible=visible)
            self._emit()

    def _edit(self, **change) -> None:
        i = self._row()
        if self._loading or i < 0:
            return
        new = replace(self._layers[i], **change)
        if new != self._layers[i]:
            self._layers[i] = new
            self._emit()

    def _remove(self) -> None:
        i = self._row()
        if i < 0:
            return
        del self._layers[i]
        self._refill(min(i, len(self._layers) - 1))
        self._emit()

    def _move(self, step: int) -> None:
        i = self._row()
        j = i + step
        if i < 0 or not 0 <= j < len(self._layers):
            return
        self._layers[i], self._layers[j] = self._layers[j], self._layers[i]
        self._refill(j)
        self._emit()

    def _emit(self) -> None:
        self.changed.emit(self.layers())
