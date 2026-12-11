"""The ASCII section of the Effects card (ascii_fx.py): a switch in the Simple view, then (only while it
is on) size, characters, colour, background, invert and contrast.

Duck-types controls.BandPicker for the panel (`values`, `load`): every ascii_* setting lives in
`values` and reaches the app as part of effects.Adjustments through `effects_changed`, like the
sliders. The custom characters are text, kept here (`text()` / `set_text`; ui.py stores them).
Imported by controls.ControlPanel once controls.py is loaded (it uses its SliderRow).
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QCheckBox, QColorDialog, QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton

from . import ascii_fx
from .controls import EFFECTS_DEBOUNCE_MS, Debouncer, SliderRow
from .theme import qcolor, set_props

_CHARSET_LABELS = ["Classic  .:-=+*#%@", "Blocks  ░▒▓█", "Binary  01", "Custom"]


def _swatch(rgb: int, size: int = 14) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(QColor(f"#{rgb:06X}"))  # the user's chosen colour, not a theme colour
    p = QPainter(pm)
    p.setPen(qcolor("text_3"))  # an outline, so paper white shows on a light button
    p.drawRect(0, 0, size - 1, size - 1)
    p.end()
    return QIcon(pm)


class AsciiSection:
    def __init__(self, panel, form: QFormLayout):
        self._panel = panel
        self._form = form
        self._loading = False
        self.values = {k: 0.0 for k in ascii_fx.KEYS}
        self.check = QCheckBox("Draw with text characters")
        self.check.setToolTip(ascii_fx.HINT)
        self.check.toggled.connect(self._on_toggled)
        form.addRow(self.check)
        self.size = SliderRow(debounce_ms=EFFECTS_DEBOUNCE_MS)
        self.size.changed.connect(lambda v: self._set("ascii_size", v))
        self.chars = QComboBox()
        self.chars.addItems(_CHARSET_LABELS)
        self.chars.currentIndexChanged.connect(lambda i: self._set("ascii_chars", max(0, i)))
        self.text_edit = QLineEdit()
        self.text_edit.setMaxLength(ascii_fx.MAX_TEXT)
        self.text_edit.setPlaceholderText("Dark to bright, e.g.  .oO@")
        self._text_debounce = Debouncer(self._emit, EFFECTS_DEBOUNCE_MS * 4, parent=panel)
        self.text_edit.textEdited.connect(lambda _t: self._text_debounce.trigger())
        self.colour = QComboBox()
        self.colour.addItems(ascii_fx.COLOURS)
        self.colour.currentIndexChanged.connect(lambda i: self._set("ascii_colour", max(0, i)))
        self.fg_button = QPushButton()
        self.fg_button.clicked.connect(lambda: self._pick("ascii_fg"))
        self.background = QComboBox()
        self.background.addItems(ascii_fx.BACKGROUNDS)
        self.background.currentIndexChanged.connect(lambda i: self._set("ascii_background", max(0, i)))
        self.bg_button = QPushButton()
        self.bg_button.clicked.connect(lambda: self._pick("ascii_bg"))
        self.invert = QCheckBox("Invert")
        self.invert.setToolTip("Bright parts get the sparse characters: for dark text on a light background")
        self.invert.toggled.connect(lambda on: self._set("ascii_invert", 1.0 if on else 0.0))
        self.contrast = SliderRow(debounce_ms=EFFECTS_DEBOUNCE_MS)
        self.contrast.changed.connect(lambda v: self._set("ascii_contrast", v))
        self.hint = set_props(QLabel("Matrix, Typewriter and Colour ASCII are in the Preset list"), role="hint")
        self.hint.setWordWrap(True)
        self._rows = [("Size", self.size), ("Characters", self.chars), ("Custom", self.text_edit),
                      ("Colour", self.colour), ("Text colour", self.fg_button), ("Background", self.background),
                      ("Fill", self.bg_button), (None, self.invert), ("Contrast", self.contrast), (None, self.hint)]
        for label, w in self._rows:
            if label is None:
                form.addRow(w)
            else:
                form.addRow(label, w)
        self.load_values(self.values)

    # -- what the panel reads -------------------------------------------------------

    def text(self) -> str:
        return self.text_edit.text()

    def set_text(self, text: str) -> None:
        """The custom characters, without emitting."""
        self.text_edit.setText(str(text)[:ascii_fx.MAX_TEXT])

    def load(self, adj) -> None:
        self.load_values({k: float(getattr(adj, k)) for k in ascii_fx.KEYS})

    def load_values(self, values: dict[str, float]) -> None:
        self.values = dict(values)
        v = self.values
        self._loading = True
        try:
            self.check.setChecked(bool(v["ascii"]))
            self.size.configure(-2, 12, round(v["ascii_size"] / 2), lambda i: float(i * 2),
                                lambda s: f"{ascii_fx.cell_width(s)} px")
            self.chars.setCurrentIndex(int(v["ascii_chars"]))
            self.colour.setCurrentIndex(int(v["ascii_colour"]))
            self.background.setCurrentIndex(int(v["ascii_background"]))
            self.invert.setChecked(bool(v["ascii_invert"]))
            self.contrast.configure(0, 100, int(v["ascii_contrast"]), float, lambda c: f"{c:.0f}")
        finally:
            self._loading = False
        self._paint_swatches()
        self.show()

    # -- visibility -----------------------------------------------------------------

    def settings_visible(self) -> bool:
        return self._form.isRowVisible(self.size)

    def show(self, everything: bool = False) -> None:
        """Settings only while on; the custom text and the colour buttons only when they are used
        (`everything`: every row, so the panel can be measured)."""
        on = everything or bool(self.values["ascii"])
        v = self.values
        extra = {self.text_edit: int(v["ascii_chars"]) == ascii_fx.CUSTOM,
                 self.fg_button: int(v["ascii_colour"]) == ascii_fx.ONE,
                 self.bg_button: int(v["ascii_background"]) == ascii_fx.CUSTOM_BG}
        for _label, w in self._rows:
            self._form.setRowVisible(w, on and (everything or extra.get(w, True)))

    # -- changes ----------------------------------------------------------------------

    def _on_toggled(self, on: bool) -> None:
        if not self._loading:
            self._set("ascii", 1.0 if on else 0.0)

    def _set(self, key: str, value: float) -> None:
        if self._loading:
            return
        self.values[key] = float(value)
        self._paint_swatches()
        self.show()
        self._emit()

    def _emit(self) -> None:
        self._panel.effects_changed.emit(self._panel.effects())

    def set_colour(self, key: str, rgb: int) -> None:
        """Set the text colour (ascii_fg) or the fill (ascii_bg) to 0xRRGGBB, as the colour dialog does."""
        self._set(key, ascii_fx.fg_value(rgb) if key == "ascii_fg" else float(rgb & 0xFFFFFF))

    def _pick(self, key: str) -> None:
        current = self._rgb(key)
        title = "Text colour" if key == "ascii_fg" else "Fill colour"
        chosen = QColorDialog.getColor(QColor(f"#{current:06X}"), self.fg_button.window(), title)
        if chosen.isValid():
            self.set_colour(key, chosen.rgb() & 0xFFFFFF)

    def _rgb(self, key: str) -> int:
        v = self.values[key]
        return ascii_fx.fg_rgb(v) if key == "ascii_fg" else int(v) & 0xFFFFFF

    def _paint_swatches(self) -> None:
        for key, button in (("ascii_fg", self.fg_button), ("ascii_bg", self.bg_button)):
            rgb = self._rgb(key)
            button.setIcon(_swatch(rgb))
            button.setText(ascii_fx.rgb_hex(rgb))
