"""Card 07 Overlays (overlay.py): a list of layers on top of the camera picture, the first at the bottom.
Each row has a checkbox (show / hide); Add opens files, Remove, Up and Down change the list. The selected
layer's position (9 anchors; dragging it on the preview moves it from there, `move_layer`), size, margin,
opacity, rotation, chroma key, "Under the effects" and, for a GIF or video, speed and "Play once" are below
the list.

`changed(list[Layer])` fires for every change (sliders debounced); ui.py hands the list to the
OverlayStack and stores it (`overlays/layers`). Imported by controls.ControlPanel once controls.py is
loaded (it uses its SliderRow).
"""
from __future__ import annotations

from dataclasses import replace
from html import escape

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QWidget)

from . import overlay
from .controls import EFFECTS_DEBOUNCE_MS, SliderRow
from .overlay import ANCHORS, KEYS, Layer

ANIMATED_EXT = (".gif", ".mp4", ".webm", ".mov", ".mkv")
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
        self.anchor.setToolTip("Where the layer sits; drag it on the preview to move it from there")
        self.anchor.currentIndexChanged.connect(lambda i: self._edit(anchor=max(0, i), dx=0, dy=0))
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
        self.rotation, self.tolerance, self.speed = (SliderRow(debounce_ms=EFFECTS_DEBOUNCE_MS) for _ in range(3))
        self.rotation.configure(-180, 180, 0, int, lambda v: f"{v}°")
        self.rotation.changed.connect(lambda v: self._edit(rotation=int(v)))
        form.addRow("Rotation", self.rotation)
        self.key = QComboBox()
        self.key.addItems(KEYS)
        self.key.setToolTip("Make a green or blue background transparent")
        self.key.currentIndexChanged.connect(lambda i: self._edit(key=max(0, i)))
        form.addRow("Chroma key", self.key)
        self.tolerance.configure(0, 100, 40, int, lambda v: f"{v}%")
        self.tolerance.changed.connect(lambda v: self._edit(tolerance=int(v)))
        form.addRow("Key amount", self.tolerance)
        self.speed.configure(25, 400, 100, int, lambda v: f"{v / 100:g}×")
        self.speed.changed.connect(lambda v: self._edit(speed=int(v)))
        form.addRow("Speed", self.speed)
        self.once = QCheckBox("Play once")
        self.once.setToolTip("Play the GIF or video once and keep its last frame (hide and show it to replay)")
        self.once.toggled.connect(lambda on: self._edit(loop=not on))
        self.under = QCheckBox("Under the effects")
        self.under.setToolTip("Draw the layer before the look and effects, so they apply to it too")
        self.under.toggled.connect(lambda on: self._edit(under=on))
        checks = QWidget()
        crow = QHBoxLayout(checks)
        crow.setContentsMargins(0, 0, 0, 0)
        crow.addWidget(self.once)
        crow.addWidget(self.under)
        crow.addStretch(1)
        form.addRow(checks)
        self._form = form
        self.error = set_props(QLabel(""), role="error")
        self.error.setTextFormat(Qt.TextFormat.PlainText)  # it quotes file names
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

    def move_layer(self, index: int, dx: int, dy: int) -> None:
        """Set a layer's offset from its anchor (dragged on the preview) and select it."""
        if not 0 <= index < len(self._layers):
            return
        if self._row() != index:
            self.list.setCurrentRow(len(self._layers) - 1 - index)
        layer = self._layers[index]
        dx, dy = max(-1000, min(1000, dx)), max(-1000, min(1000, dy))
        if (layer.dx, layer.dy) != (dx, dy):
            self._layers[index] = replace(layer, dx=dx, dy=dy)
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
                # the tag makes Qt read it as rich text, so the escapes are undone; pre-wrap keeps every space
                item.setToolTip(f'<p style="white-space:pre-wrap">{escape(layer.path)}</p>')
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
        for w in (self.remove_button, self.anchor, self.size, self.margin, self.opacity, self.rotation, self.key,
                  self.under):
            w.setEnabled(has)
        self.up_button.setEnabled(has and i < len(self._layers) - 1)
        self.down_button.setEnabled(has and i > 0)
        layer = self._layers[i] if has else None
        animated = layer is not None and layer.path.lower().endswith(ANIMATED_EXT)
        self.speed.setEnabled(animated)
        self.once.setEnabled(animated)
        self.tolerance.setEnabled(layer is not None and layer.key > 0)
        if layer is None:
            return
        self._loading = True
        try:
            self.anchor.setCurrentIndex(layer.anchor)
            self.size.set_silently(layer.size)
            self.margin.set_silently(layer.margin)
            self.opacity.set_silently(layer.opacity)
            self.rotation.set_silently(layer.rotation)
            self.key.setCurrentIndex(layer.key)
            self.tolerance.set_silently(layer.tolerance)
            self.speed.set_silently(layer.speed)
            self.once.setChecked(not layer.loop)
            self.under.setChecked(layer.under)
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
            self.tolerance.setEnabled(new.key > 0)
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
