"""Right-hand control panel: camera, stream and output settings.

Emits `command(dict)` with CONTROL payloads, `transform_changed(mirror, flip, rotate)` for
the local output transform and `auto_rotate_changed(on)` for following the phone's rotation.
Camera controls are enabled only when the selected camera's HELLO entry advertises the
matching capability; stream settings and the mic work whenever
a phone is connected. The stream widgets mirror every CONFIG from the phone (`set_config`),
so they always show what is really streaming and the next change starts from it.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QButtonGroup,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import depth, heat
from .effects import (GRADE_REGIONS, LENS_MODE_KEY, MIX_BANDS, SIMPLE_KEYS, SLIDERS, SLIDERS_BY_KEY, Adjustments,
                      advanced_in_use)
from .lens import MODES as LENS_MODES
from .looks import LOOKS
from .presets import Preset
from .theme import SPACE, mono, set_props
from .widgets import Card, Segmented

DEBOUNCE_MS = 150
EFFECTS_DEBOUNCE_MS = 60  # effect bakes keep only the latest request, so react sooner
RESOLUTIONS = [("720p", 1280, 720), ("1080p", 1920, 1080), ("2160p", 3840, 2160)]
FPS_CHOICES = [30, 60]
CODECS = ["h264", "hevc"]
BITRATE_RANGE = (4, 50)  # Mbit/s
VOICE_STRENGTH = 80  # percent: noise removal at first
DEFAULT_STREAM = {"res": "1080p", "fps": 30, "mbps": 16, "codec": "h264"}
WB_MODES = ["auto", "daylight", "cloudy", "incandescent", "fluorescent", "manual"]
KELVIN_RANGE = (2000, 10000)
ROTATIONS = [0, 90, 180, 270]
SHUTTER_STEPS = 100
FOCUS_STEPS = 100


class Debouncer(QObject):
    """Calls `fn` once, `ms` after the last `trigger()`."""

    def __init__(self, fn: Callable[[], None], ms: int = DEBOUNCE_MS, parent: QObject | None = None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(ms)
        self._timer.timeout.connect(fn)

    def trigger(self) -> None:
        self._timer.start()

    def cancel(self) -> None:
        self._timer.stop()

    @property
    def pending(self) -> bool:
        return self._timer.isActive()


class SliderRow(QWidget):
    """Slider + value label. `changed(value)` fires debounced, only for user changes."""

    changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, debounce_ms: int = DEBOUNCE_MS):
        super().__init__(parent)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.label = set_props(mono(QLabel()), role="value")
        self.label.setMinimumWidth(70)
        self.label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.slider, 1)
        row.addWidget(self.label)
        self._to_value: Callable[[int], object] = lambda i: i
        self._fmt: Callable[[object], str] = str
        self._silent = False
        self._debounce = Debouncer(lambda: self.changed.emit(self.value()), debounce_ms, parent=self)
        self.slider.valueChanged.connect(self._on_moved)

    def configure(self, lo: int, hi: int, pos: int, to_value: Callable[[int], object],
                  fmt: Callable[[object], str]) -> None:
        self._to_value, self._fmt = to_value, fmt
        self._silent = True
        try:
            self.slider.setRange(lo, hi)
            self.slider.setValue(pos)
        finally:
            self._silent = False
        self.label.setText(fmt(self.value()))

    def value(self) -> object:
        return self._to_value(self.slider.value())

    def set_silently(self, pos: int) -> None:
        """Move the slider without emitting `changed` (mirroring the phone)."""
        self._silent = True
        try:
            self.slider.setValue(pos)
        finally:
            self._silent = False

    def busy(self) -> bool:
        """The user is dragging it, or a change of theirs is still waiting to be sent."""
        return self.slider.isSliderDown() or self._debounce.pending

    def _on_moved(self, _pos: int) -> None:
        self.label.setText(self._fmt(self.value()))
        if not self._silent:
            self._debounce.trigger()


def focus_label(diopters: float | None) -> str:
    """The focus distance in words, as on the phone: "Auto", "∞", "35 cm", "1.5 m"."""
    if diopters is None:
        return "Auto"
    if diopters <= 0.01:
        return "∞"
    if diopters > 1:
        return f"{round(100 / diopters)} cm"
    m = round(10 / diopters) / 10
    return f"{m:g} m"


def _range(cam: dict, key: str) -> tuple[float, float] | None:
    v = cam.get(key)
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v) and v[1] > v[0]:
        return float(v[0]), float(v[1])
    return None


def _fmt_shutter(ns: object) -> str:
    ns = float(ns)
    return f"{ns / 1e9:.1f} s" if ns >= 0.5e9 else f"1/{round(1e9 / ns)} s"


def _form(card: Card) -> QFormLayout:
    form = QFormLayout()
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(12)
    form.setVerticalSpacing(8)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    card.add(form)
    return form


def camera_label(cam: dict) -> str:
    """The phone's name for a camera or lens ("Tele 5×"), else "<id> (<facing>)" as older phones send."""
    label = cam.get("label")
    if isinstance(label, str) and label.strip():
        return label.strip()
    facing = cam.get("facing")
    return f"{cam.get('id')} ({facing})" if facing else str(cam.get("id"))


def _set_items_enabled(combo: QComboBox | Segmented, enabled: Callable[[int], bool]) -> None:
    model = combo.model()
    for i in range(combo.count()):
        model.item(i).setEnabled(enabled(i))
    if not model.item(combo.currentIndex()).isEnabled():
        first = next((i for i in range(combo.count()) if model.item(i).isEnabled()), 0)
        combo.setCurrentIndex(first)


class ControlPanel(QWidget):
    command = Signal(dict)
    phone_mic_changed = Signal(bool)  # the user's "Phone microphone" choice (ui.py remembers it)
    voice_changed = Signal(str, int)  # noise removal for that mic: "off" / "noise", strength in percent
    cable_missing = Signal()  # "Phone microphone" turned on without VB-Cable: it went back off
    transform_changed = Signal(bool, bool, int)
    auto_rotate_changed = Signal(bool)
    look_selected = Signal(str)  # a looks.LOOKS key, or "" for none
    look_strength_changed = Signal(int)  # percent 0..100
    lut_load_requested = Signal()
    lut_clear_requested = Signal()
    lut_strength_changed = Signal(int)  # percent 0..100
    effects_changed = Signal(object)  # effects.Adjustments
    advanced_toggled = Signal(bool)  # the Effects card's Advanced switch, user changes only
    preset_selected = Signal(str)  # a preset name, or "" for None
    preset_save_as = Signal()
    preset_save = Signal()
    preset_rename = Signal()
    preset_delete = Signal()
    preset_export = Signal()
    preset_import = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hello: dict | None = None
        self._cameras: list[dict] = []
        self._cam: dict = {}
        self._loading = False  # True while widgets are repopulated: no commands
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 8, 8)
        layout.setSpacing(16)
        layout.addWidget(self._build_stream())
        layout.addWidget(self._build_camera_output())
        layout.addWidget(self._build_looks_lut())
        layout.addWidget(self._build_effects())
        layout.addWidget(self._build_overlays())
        layout.addStretch(1)
        self.set_hello(None)

    # -- construction ---------------------------------------------------

    def _build_stream(self) -> Card:
        box = Card(3, "Stream")
        form = _form(box)
        self.camera_combo = QComboBox()
        self.camera_combo.currentIndexChanged.connect(self._on_camera_selected)
        form.addRow("Camera", self.camera_combo)
        self.res_combo = Segmented()
        for name, w, h in RESOLUTIONS:
            self.res_combo.addItem(name, (w, h))
            self.res_combo.item(self.res_combo.count() - 1)._button.setToolTip(f"{w}x{h}")
        self.fps_combo = Segmented()
        for fps in FPS_CHOICES:
            self.fps_combo.addItem(f"{fps} fps", fps)
        self.bitrate_spin = mono(QSpinBox())
        self.bitrate_spin.setRange(*BITRATE_RANGE)
        self.bitrate_spin.setSuffix(" Mbit/s")
        self.codec_combo = Segmented()
        for codec in CODECS:
            self.codec_combo.addItem(codec.upper().replace("H264", "H.264"), codec)
        self._stream_debounce = Debouncer(self._send_stream, parent=self)
        self.res_combo.currentIndexChanged.connect(self._on_res_changed)
        self.fps_combo.currentIndexChanged.connect(self._on_res_changed)  # fps also gates the codecs
        for signal in (self.bitrate_spin.valueChanged, self.codec_combo.currentIndexChanged):
            signal.connect(self._stream_changed)
        form.addRow("Resolution", self.res_combo)
        form.addRow("Frame rate", self.fps_combo)
        form.addRow("Bitrate", self.bitrate_spin)
        form.addRow("Codec", self.codec_combo)
        self.mic_check = QCheckBox("Phone microphone")  # off by default; ui.py restores the user's choice
        self.cable_check = lambda: True  # ui.py: is VB-Cable installed (the phone mic plays into it)
        self.mic_check.toggled.connect(self._on_mic_toggled)
        form.addRow(self.mic_check)
        self.voice_combo = Segmented()
        self.voice_combo.addItem("Off", "off")
        self.voice_combo.addItem("Noise removal", "noise")
        self.voice_strength = SliderRow()
        self.voice_strength.configure(0, 100, VOICE_STRENGTH, int, lambda v: f"{v} %")
        self.voice_hint = set_props(QLabel(), role="error")  # why it stopped
        self.voice_hint.setWordWrap(True)
        self.voice_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.voice_hint.hide()
        self.voice_combo.currentIndexChanged.connect(self._on_voice_changed)
        self.voice_strength.changed.connect(self._on_voice_changed)
        self.mic_check.toggled.connect(self._sync_voice)
        form.addRow("Voice", self.voice_combo)
        form.addRow("Strength", self.voice_strength)
        form.addRow(self.voice_hint)
        self._sync_voice()
        return box

    def _build_camera_output(self) -> Card:
        box = Card(4, "Camera & output")
        self._build_output(box)
        self._build_camera(box)
        return box

    def _build_camera(self, box: Card) -> None:
        form = _form(box)
        form.addRow(set_props(QLabel("Phone camera"), role="section"))
        self.zoom = SliderRow()
        self.zoom.changed.connect(lambda r: self._send({"cmd": "zoom", "ratio": r}))
        form.addRow("Zoom", self.zoom)

        self.torch_check = QCheckBox("Torch")
        self.torch_check.toggled.connect(lambda on: self._send({"cmd": "torch", "on": on}))
        self.af_lock_check = QCheckBox("AF lock")
        self.af_lock_check.toggled.connect(lambda on: self._send({"cmd": "af_lock", "on": on}))
        self.ae_lock_check = QCheckBox("AE lock")
        self.ae_lock_check.toggled.connect(lambda on: self._send({"cmd": "ae_lock", "on": on}))
        locks = QHBoxLayout()
        for w in (self.torch_check, self.af_lock_check, self.ae_lock_check):
            locks.addWidget(w)
        form.addRow(locks)

        self.exposure = SliderRow()
        self.exposure.changed.connect(lambda i: self._send({"cmd": "exposure_comp", "index": i}))
        form.addRow("Exposure", self.exposure)

        self.wb_combo = QComboBox()
        self.wb_combo.currentIndexChanged.connect(self._on_wb_changed)
        form.addRow("White balance", self.wb_combo)
        self.kelvin = SliderRow()
        self.kelvin.changed.connect(lambda _k: self._send_wb())
        form.addRow("Kelvin", self.kelvin)

        self.iso_auto, self.iso = QCheckBox("Auto"), SliderRow()
        self.iso_auto.toggled.connect(lambda _on: self._send_iso())
        self.iso.changed.connect(lambda _v: self._send_iso())
        form.addRow("ISO", self._with_auto(self.iso_auto, self.iso))

        self.shutter_auto, self.shutter = QCheckBox("Auto"), SliderRow()
        self.shutter_auto.toggled.connect(lambda _on: self._send_shutter())
        self.shutter.changed.connect(lambda _v: self._send_shutter())
        form.addRow("Shutter", self._with_auto(self.shutter_auto, self.shutter))

        self.focus_auto, self.focus = QCheckBox("Auto"), SliderRow()
        self._focus_local_until = 0.0  # until then the phone's STATUS focus is not mirrored (see show_phone_focus)
        self.focus_auto.toggled.connect(lambda _on: self._send_focus())
        self.focus.changed.connect(lambda _v: self._send_focus())
        form.addRow("Focus", self._with_auto(self.focus_auto, self.focus))

        self.stab_check = QCheckBox("Stabilization")
        self.stab_check.toggled.connect(lambda on: self._send({"cmd": "stabilization", "on": on}))
        form.addRow(self.stab_check)

    def _build_output(self, box: Card) -> None:
        form = _form(box)
        form.addRow(set_props(QLabel("Output (every source)"), role="section"))
        self.mirror_check = QCheckBox("Mirror")
        self.flip_check = QCheckBox("Flip")
        row = QHBoxLayout()
        row.addWidget(self.mirror_check)
        row.addWidget(self.flip_check)
        form.addRow(row)
        self.rotate_combo = Segmented()
        for deg in ROTATIONS:
            self.rotate_combo.addItem(f"{deg}°", deg)
        form.addRow("Rotate", self.rotate_combo)
        # The phone reports how it is held; on, that rotation is added to the one above.
        self.auto_rotate_check = QCheckBox("Auto-rotate")
        self.auto_rotate_check.setChecked(True)
        self.auto_rotate_check.toggled.connect(self.auto_rotate_changed)
        form.addRow(self.auto_rotate_check)
        self.mirror_check.toggled.connect(self._emit_transform)
        self.flip_check.toggled.connect(self._emit_transform)
        self.rotate_combo.currentIndexChanged.connect(self._emit_transform)

    def _build_looks_lut(self) -> Card:
        box = Card(5, "Looks & LUT")
        self._build_looks(box)
        self._build_lut(box)
        return box

    def _build_looks(self, box: Card) -> None:
        box.add(set_props(QLabel("Looks"), role="section"))
        track = set_props(QFrame(), role="segmented")
        grid = QGridLayout(track)
        grid.setContentsMargins(3, 3, 3, 3)
        grid.setHorizontalSpacing(2)
        grid.setVerticalSpacing(2)
        self.look_group = QButtonGroup(self)
        self.look_group.setExclusive(True)
        self.look_buttons: dict[str, QPushButton] = {}
        for i, (key, name) in enumerate([("", "None")] + [(lk.key, lk.name) for lk in LOOKS]):
            b = set_props(QPushButton(name.replace("&", "&&")), segment=True)  # & would be a shortcut marker
            b.setCheckable(True)
            b.setToolTip(next((lk.note for lk in LOOKS if lk.key == key), "No look"))
            b.clicked.connect(lambda _checked=False, k=key: self.look_selected.emit(k))
            self.look_group.addButton(b)
            self.look_buttons[key] = b
            grid.addWidget(b, i // 2, i % 2)
        self.look_buttons[""].setChecked(True)
        box.add(track)
        self.look_note = set_props(QLabel(), role="secondary")
        self.look_note.setWordWrap(True)
        box.add(self.look_note)
        form = QFormLayout()
        self.look_strength = SliderRow()
        self.look_strength.configure(0, 100, 100, int, lambda v: f"{v} %")
        self.look_strength.changed.connect(lambda v: self.look_strength_changed.emit(int(v)))
        form.addRow("Strength", self.look_strength)
        box.add(form)
        self.set_look("")

    def set_look(self, key: str, status: str = "") -> None:
        """Show `key` (\"\" = none) as the selected look without emitting look_selected;
        `status` replaces the description (e.g. while it is being prepared)."""
        button = self.look_buttons.get(key, self.look_buttons[""])
        button.setChecked(True)
        look = next((lk for lk in LOOKS if lk.key == key), None)
        self.look_note.setText(status or (look.note if look else "Built-in film looks, applied after the LUT"))
        self.look_strength.setEnabled(look is not None)

    def look_key(self) -> str:
        return next((k for k, b in self.look_buttons.items() if b.isChecked()), "")

    def look_strength_pct(self) -> int:
        return int(self.look_strength.value())

    def set_look_strength_pct(self, pct: int) -> None:
        """Set the look strength slider (clamped to 0..100) without emitting look_strength_changed."""
        self.look_strength.configure(0, 100, max(0, min(100, int(pct))), int, lambda v: f"{v} %")

    def _build_lut(self, box: Card) -> None:
        form = _form(box)
        form.addRow(set_props(QLabel("LUT (applied before the look)"), role="section"))
        self.lut_name_label = QLabel()
        self.lut_name_label.setWordWrap(True)
        self.lut_name_label.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.lut_name_label)
        self.lut_load_button = QPushButton("Load .cube...")
        self.lut_load_button.clicked.connect(self.lut_load_requested)
        self.lut_clear_button = QPushButton("Clear")
        self.lut_clear_button.clicked.connect(self.lut_clear_requested)
        row = QHBoxLayout()
        row.addWidget(self.lut_load_button)
        row.addWidget(self.lut_clear_button)
        form.addRow(row)
        self.lut_strength = SliderRow()
        self.lut_strength.configure(0, 100, 100, int, lambda v: f"{v} %")
        self.lut_strength.changed.connect(lambda v: self.lut_strength_changed.emit(int(v)))
        form.addRow("Strength", self.lut_strength)
        self.set_lut_name(None)

    def set_lut_name(self, name: str | None) -> None:
        """Show the loaded LUT's name (None = no LUT: Clear and Strength disabled)."""
        self.lut_name_label.setText(name if name else "No LUT loaded")
        self.lut_clear_button.setEnabled(bool(name))
        self.lut_strength.setEnabled(bool(name))

    def lut_strength_pct(self) -> int:
        return int(self.lut_strength.value())

    def set_lut_strength_pct(self, pct: int) -> None:
        """Set the strength slider (clamped to 0..100) without emitting lut_strength_changed."""
        self.lut_strength.configure(0, 100, max(0, min(100, int(pct))), int, lambda v: f"{v} %")

    def _build_effects(self) -> Card:
        box = Card(6, "Effects")
        hint = set_props(QLabel("Live on the virtual camera, on top of the LUT and the look's colours. "
                                "Double-click a slider to reset it."),
                         role="hint")
        hint.setWordWrap(True)
        box.add(hint)
        box.add(self._build_preset_row())
        self.effect_sliders: dict[str, SliderRow] = {}  # the plain sliders, by Adjustments field
        self.pickers: dict[str, BandPicker] = {}  # sections whose sliders come per band / region
        form = _form(box)  # one form, so every slider lines up
        self._effects_form = form
        # Simple view (effects.SIMPLE): a few sliders with plain names and a hint under each, always shown
        for key in SIMPLE_KEYS:
            sl = SLIDERS_BY_KEY[key]
            self._add_effect_slider(form, sl)
            note = set_props(QLabel(sl.hint), role="hint")
            note.setWordWrap(True)
            note.setContentsMargins(0, -SPACE["xs"] // 2, 0, 0)  # closer to its own slider than to the next one
            form.addRow(note)
        zoom = self.effect_sliders["fx_zoom"]  # Pan moves a zoomed-in picture: nothing to move at Zoom 0
        zoom.slider.valueChanged.connect(lambda pos: self._gate_pan(pos != 0))
        # Styles: a switch each (Lens: its strength), with their settings only while on, in the Simple view
        form.addRow(set_props(QLabel(heat.SECTION), role="section"))
        self.heat_section = self.pickers[heat.SECTION] = HeatSection(self, form)
        form.addRow(set_props(QLabel("ASCII"), role="section"))
        from .ascii_panel import AsciiSection  # it builds on this module's SliderRow
        self.ascii_section = self.pickers["ASCII"] = AsciiSection(self, form)
        form.addRow(set_props(QLabel("Lens"), role="section"))
        for sl in SLIDERS:
            if sl.section != "Lens":
                continue
            if sl.key == LENS_MODE_KEY:  # a Fill / Circle choice, not a slider
                form.addRow(sl.label, self._build_lens_mode())
            else:
                self._add_effect_slider(form, sl)
        form.addRow(set_props(QLabel(depth.SECTION), role="section"))
        self.depth_section = self.pickers[depth.SECTION] = DepthSection(self, form)
        # Advanced: every other slider, behind a remembered switch (ui.py keeps it in effects/advanced)
        self.advanced_check = QCheckBox("Advanced")
        self.advanced_check.setToolTip("Show every effect: tone, colour mix, colour grading, film and detail")
        self.advanced_check.toggled.connect(self._on_advanced_toggled)
        form.addRow(self.advanced_check)
        self.advanced_note = QWidget()  # shown while Advanced is hidden but one of its sliders is not 0
        note_row = QHBoxLayout(self.advanced_note)
        note_row.setContentsMargins(0, 0, 0, 0)
        note_row.addWidget(set_props(QLabel("Advanced settings in use"), role="hint"), 1)
        self.advanced_show_button = QPushButton("Show")
        self.advanced_show_button.clicked.connect(lambda: self.advanced_check.setChecked(True))
        note_row.addWidget(self.advanced_show_button)
        form.addRow(self.advanced_note)
        self._advanced_note_row = form.rowCount() - 1
        first_advanced = form.rowCount()
        self._effect_groups: dict[str, tuple[QPushButton, range]] = {}  # sections with a header that opens them
        self._open_groups: set[str] = set()  # closed at first
        sections = list(dict.fromkeys(sl.section for sl in SLIDERS if sl.level != "simple"))
        for section in sections:
            sliders = [sl for sl in SLIDERS if sl.section == section and sl.level != "simple"]
            banded = [sl for sl in sliders if sl.band]
            if banded:  # colour mix, colour grading: many sliders, so a header opens them
                header = set_props(QPushButton(), role="tab")
                header.setCursor(Qt.CursorShape.PointingHandCursor)
                header.clicked.connect(lambda _checked=False, s=section: self._toggle_group(s))
                form.addRow(header)
                start = form.rowCount()
                self.pickers[section] = BandPicker(self, banded, form)
            else:
                form.addRow(set_props(QLabel(section), role="section"))
            for sl in sliders:
                if not sl.band:
                    self._add_effect_slider(form, sl)
            if banded:
                self._effect_groups[section] = (header, range(start, form.rowCount()))
        self._advanced_rows = range(first_advanced, form.rowCount())
        self.effects_changed.connect(lambda _adj: self._refresh_advanced())
        mix = self.pickers["Colour mix"]
        self.mix_rows, self.band_buttons, self.select_band = mix.rows, mix.buttons, mix.select
        grading = self.pickers["Colour grading"]
        self.grade_rows, self.region_buttons, self.select_region = grading.rows, grading.buttons, grading.select
        self.effects_reset_button = QPushButton("Reset all")
        self.effects_reset_button.clicked.connect(self._reset_effects)
        box.add(self.effects_reset_button)
        self.set_effects(Adjustments())
        self._gate_pan(False)
        self._show_effect_rows()
        return box

    def _build_overlays(self) -> Card:
        box = Card(7, "Overlays")
        from .overlay_panel import OverlayPanel  # it builds on this module's SliderRow
        self.overlays = OverlayPanel(_form(box), parent=self)
        return box

    def _add_effect_slider(self, form: QFormLayout, sl) -> None:
        row = self._effect_row()
        row.slider.setProperty("effect", sl.key)
        if sl.hint:
            row.setToolTip(sl.hint)
        self.effect_sliders[sl.key] = row
        form.addRow(sl.label, row)

    def _gate_pan(self, on: bool) -> None:
        for key in ("fx_pan_x", "fx_pan_y"):
            row = self.effect_sliders[key]
            row.setEnabled(on)
            self._effects_form.labelForField(row).setEnabled(on)

    def advanced(self) -> bool:
        return self.advanced_check.isChecked()

    def set_advanced(self, on: bool) -> None:
        """Show or hide the Advanced effects without emitting advanced_toggled."""
        self.advanced_check.blockSignals(True)
        self.advanced_check.setChecked(bool(on))
        self.advanced_check.blockSignals(False)
        self._show_effect_rows()

    def _on_advanced_toggled(self, on: bool) -> None:
        self._show_effect_rows()
        self.advanced_toggled.emit(on)

    def _toggle_group(self, section: str) -> None:
        self._open_groups ^= {section}
        self._show_effect_rows()

    def _show_effect_rows(self, everything: bool = False) -> None:
        """Hide what the switch and the closed sections hide (`everything`: show every row, to measure)."""
        form, on = self._effects_form, everything or self.advanced_check.isChecked()
        for i in self._advanced_rows:
            form.setRowVisible(i, on)
        for section, (_header, rows) in self._effect_groups.items():
            if on and not everything and section not in self._open_groups:
                for i in rows:
                    form.setRowVisible(i, False)
        # the styles' settings show only while each is on (`everything`: all of them, to measure)
        for name in ("heat_section", "depth_section"):
            section = getattr(self, name, None)
            if section is not None:
                section._show(everything)
        ascii_section = getattr(self, "ascii_section", None)
        if ascii_section is not None:
            ascii_section.show(everything)
        self._refresh_advanced()

    def _refresh_advanced(self) -> None:
        """The "Advanced settings in use" line and the headers of closed sections that hold a change."""
        adj = self.effects()
        hidden = not self.advanced_check.isChecked()
        self._effects_form.setRowVisible(self._advanced_note_row, hidden and advanced_in_use(adj))
        for section, (header, _rows) in self._effect_groups.items():
            is_open = section in self._open_groups
            keys = [sl.key for sl in SLIDERS if sl.section == section]
            used = not is_open and any(getattr(adj, k) for k in keys)
            header.setText(f"{section}{' •' if used else ''}  {'−' if is_open else '+'}")
            header.setToolTip("Hide" if is_open else "Show")

    @contextmanager
    def all_effect_rows_shown(self) -> Iterator[None]:
        """Every Effects row shown for the duration, so the panel can be measured as wide as Advanced
        needs (turning it on later then clips nothing); the labels keep that width afterwards."""
        self._show_effect_rows(everything=True)
        form = self._effects_form
        labels = [form.itemAt(i, QFormLayout.ItemRole.LabelRole) for i in range(form.rowCount())]
        labels = [item.widget() for item in labels if item is not None and item.widget() is not None]
        for label in labels:
            label.setMinimumWidth(0)
        width = max(label.sizeHint().width() for label in labels)
        for label in labels:
            label.setMinimumWidth(width)  # the label column doesn't move when Advanced opens
        try:
            yield
        finally:
            self._show_effect_rows()

    def _build_lens_mode(self) -> Segmented:
        self.lens_mode = Segmented()
        for label, mode in LENS_MODES:
            self.lens_mode.addItem(label, mode)
        self.lens_mode.setToolTip("Fill: zoomed so no black shows. Circle: a round picture, black outside.")
        self.lens_mode.currentIndexChanged.connect(lambda _i: self.effects_changed.emit(self.effects()))
        return self.lens_mode

    def _build_preset_row(self) -> QWidget:
        """Preset: [list], and under it Save as / Save / more (one row was wider than the panel)."""
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(QLabel("Preset"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItem("None", "")
        self.preset_combo.currentIndexChanged.connect(self._preset_index_changed)
        top.addWidget(self.preset_combo, 1)
        outer.addLayout(top)
        lay = QHBoxLayout()
        lay.addStretch(1)
        outer.addLayout(lay)
        self.preset_save_as_button = QPushButton("Save as…")
        self.preset_save_as_button.clicked.connect(self.preset_save_as)
        self.preset_save_button = QPushButton("Save")
        self.preset_save_button.clicked.connect(self.preset_save)
        self.preset_menu_button = QToolButton()
        self.preset_menu_button.setText("More")  # Rename, Delete, Export, Import
        self.preset_menu_button.setToolTip("Rename, delete, export or import presets")
        self.preset_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.preset_menu_button)
        self.preset_actions: dict[str, QAction] = {}
        for key, label, sig in (("rename", "Rename", self.preset_rename), ("delete", "Delete", self.preset_delete),
                                ("export", "Export…", self.preset_export), ("import", "Import…", self.preset_import)):
            act = menu.addAction(label)
            act.triggered.connect(lambda _checked=False, sig=sig: sig.emit())
            self.preset_actions[key] = act
        self.preset_menu_button.setMenu(menu)
        for w in (self.preset_save_as_button, self.preset_save_button, self.preset_menu_button):
            lay.addWidget(w)
        self._preset_builtin: set[str] = set()
        self._preset_state_changed()
        return row

    def set_presets(self, presets: list[Preset], current: str) -> None:
        """Refill the preset list (None, built-ins, then user presets) and select `current`; emits nothing.

        Clears the modified marker; the caller re-applies it.
        """
        combo = self.preset_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("None", "")
        for p in sorted(presets, key=lambda p: not p.builtin):  # stable: built-ins first
            combo.addItem(f"{p.name} (built-in)" if p.builtin else p.name, p.name)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)
        self._preset_builtin = {p.name for p in presets if p.builtin}
        self._preset_state_changed()

    def current_preset(self) -> str:
        return self.preset_combo.currentData() or ""

    def set_preset_modified(self, on: bool) -> None:
        i = self.preset_combo.currentIndex()
        if i <= 0:
            return
        base = self.preset_combo.itemText(i).removesuffix(" •")
        self.preset_combo.setItemText(i, base + " •" if on else base)

    def _clear_preset_marker(self) -> None:
        combo = self.preset_combo
        for i in range(combo.count()):
            combo.setItemText(i, combo.itemText(i).removesuffix(" •"))

    def _preset_index_changed(self, _index: int) -> None:
        self._clear_preset_marker()
        self._preset_state_changed()
        self.preset_selected.emit(self.current_preset())

    def _preset_state_changed(self) -> None:
        name = self.current_preset()
        user = bool(name) and name not in self._preset_builtin
        self.preset_save_button.setEnabled(user)
        self.preset_actions["rename"].setEnabled(user)
        self.preset_actions["delete"].setEnabled(user)
        self.preset_actions["export"].setEnabled(bool(name))

    def _effect_row(self) -> SliderRow:
        row = SliderRow(debounce_ms=EFFECTS_DEBOUNCE_MS)
        row.changed.connect(lambda _v: self.effects_changed.emit(self.effects()))
        row.slider.installEventFilter(self)
        return row

    @staticmethod
    def _configure_effect(row: SliderRow, sl, value: float) -> None:
        row._debounce.cancel()
        lo, hi = round(sl.lo / sl.step), round(sl.hi / sl.step)
        pos = max(lo, min(hi, round(value / sl.step)))
        row.configure(lo, hi, pos, lambda i, st=sl.step: round(i * st, 2), sl.fmt)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if isinstance(obj, QSlider) and event.type() == QEvent.Type.MouseButtonDblClick:
            key = obj.property("effect")
            picker = self.pickers.get(obj.property("picker") or "")
            if picker is not None:
                key = picker.key(obj.property("prop"))
            if key:
                self.set_effects(self.effects().with_value(key, 0.0))
                self.effects_changed.emit(self.effects())
                return True
        return super().eventFilter(obj, event)

    def effects(self) -> Adjustments:
        adj = Adjustments()
        for key, row in self.effect_sliders.items():
            adj = adj.with_value(key, float(row.value()))
        for picker in self.pickers.values():
            for key, value in picker.values.items():
                adj = adj.with_value(key, value)
        return adj.with_value(LENS_MODE_KEY, float(self.lens_mode.currentData() or 0))

    def set_effects(self, adj: Adjustments) -> None:
        """Show `adj` on the sliders without emitting effects_changed."""
        for key, row in self.effect_sliders.items():
            self._configure_effect(row, SLIDERS_BY_KEY[key], getattr(adj, key))
        for picker in self.pickers.values():
            picker.load(adj)
        self.lens_mode.blockSignals(True)
        self.lens_mode.setCurrentIndex(max(0, self.lens_mode.findData(int(getattr(adj, LENS_MODE_KEY)))))
        self.lens_mode.blockSignals(False)
        self._refresh_advanced()

    def _reset_effects(self) -> None:
        self.set_effects(Adjustments())
        self.preset_combo.blockSignals(True)  # selecting None here is not a user choice
        self.preset_combo.setCurrentIndex(0)
        self.preset_combo.blockSignals(False)
        self._clear_preset_marker()
        self._preset_state_changed()
        self.effects_changed.emit(self.effects())

    @staticmethod
    def _with_auto(auto: QCheckBox, row: SliderRow) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(auto)
        lay.addWidget(row, 1)
        auto.toggled.connect(lambda on: row.setEnabled(auto.isEnabled() and not on))
        return w

    # -- public -----------------------------------------------------------

    def transform(self) -> tuple[bool, bool, int]:
        return self.mirror_check.isChecked(), self.flip_check.isChecked(), self.rotate_combo.currentData()

    def set_transform(self, mirror: bool, flip: bool, rotate: int) -> None:
        """Set the output transform widgets (rotate not in ROTATIONS -> 0); emits transform_changed once."""
        widgets = (self.mirror_check, self.flip_check, self.rotate_combo)
        for w in widgets:
            w.blockSignals(True)
        try:
            self.mirror_check.setChecked(bool(mirror))
            self.flip_check.setChecked(bool(flip))
            self.rotate_combo.setCurrentIndex(max(0, self.rotate_combo.findData(rotate)))
        finally:
            for w in widgets:
                w.blockSignals(False)
        self._emit_transform()

    def auto_rotate(self) -> bool:
        return self.auto_rotate_check.isChecked()

    def set_auto_rotate(self, on: bool) -> None:
        """Set the Auto-rotate checkbox; emits auto_rotate_changed once."""
        self.auto_rotate_check.blockSignals(True)
        try:
            self.auto_rotate_check.setChecked(bool(on))
        finally:
            self.auto_rotate_check.blockSignals(False)
        self.auto_rotate_changed.emit(self.auto_rotate())

    def focus_point_enabled(self) -> bool:
        """Tap-to-focus/meter needs a camera with focus or exposure control."""
        return self._hello is not None and (self._has_focus() or _range(self._cam, "ev") is not None)

    def set_hello(self, hello: dict | None) -> None:
        """Repopulate from a HELLO (None = disconnected: everything phone-side disabled)."""
        self._hello = hello
        self._stream_debounce.cancel()
        self._loading = True
        try:
            self.camera_combo.clear()
            cameras = (hello or {}).get("cameras")
            self._cameras = [c for c in cameras if isinstance(c, dict)] if isinstance(cameras, list) else []
            for cam in self._cameras:
                self.camera_combo.addItem(camera_label(cam))
            self._reset_stream_widgets()
        finally:
            self._loading = False
        connected = hello is not None
        self.camera_combo.setEnabled(connected and self.camera_combo.count() > 0)
        for w in (self.res_combo, self.fps_combo, self.bitrate_spin, self.codec_combo, self.mic_check):
            w.setEnabled(connected)
        self.mic_check.setToolTip("")
        self.set_voice_problem("")
        self._apply_camera(self._selected_camera())

    def set_phone_audio(self, on: bool) -> None:
        """The phone's STATUS says whether it sends mic audio at all (its card 02 Microphone switch, or no
        mic permission). The checkbox stays usable: ticking it asks the phone to switch its mic on."""
        waiting = self.mic_check.isChecked() and not on
        self.mic_check.setToolTip(
            "Waiting for the phone: allow the microphone there" if waiting
            else "" if on else "The phone's microphone is off: tick this to switch it on")

    def set_voice(self, voice: str, strength: int) -> None:
        """Restore the remembered choice, without `voice_changed`."""
        self.voice_combo.blockSignals(True)
        self.voice_combo.setCurrentIndex(max(0, self.voice_combo.findData(voice)))
        self.voice_combo.blockSignals(False)
        self.voice_strength.set_silently(strength)  # the slider keeps it within 0..100
        self._sync_voice()

    def set_voice_problem(self, text: str) -> None:
        self.voice_hint.setText(text)
        self.voice_hint.setVisible(bool(text))

    def _on_voice_changed(self, _=None) -> None:
        self._sync_voice()
        self.voice_changed.emit(self.voice_combo.currentData(), self.voice_strength.value())

    def _sync_voice(self, _=None) -> None:
        mic = self.mic_check.isChecked()
        self.voice_combo.setEnabled(mic)
        self.voice_strength.setEnabled(mic and self.voice_combo.currentData() == "noise")

    def _on_mic_toggled(self, on: bool) -> None:
        if on and not self.cable_check():
            self.mic_check.blockSignals(True)
            self.mic_check.setChecked(False)
            self.mic_check.blockSignals(False)
            self.cable_missing.emit()
            return
        if not self._loading:
            self.phone_mic_changed.emit(on)
        self._send({"cmd": "mic", "on": on})

    def set_config(self, cfg: dict) -> None:
        """Mirror a CONFIG (what the phone is really streaming) in the stream widgets, without
        sending anything. Ignored while disconnected, and while a user change is still waiting
        to be sent: that change makes the phone answer with a fresh CONFIG, mirrored then."""
        if self._hello is None or self._stream_debounce.pending:
            return
        self._loading = True
        try:
            cam_id = cfg.get("camera")
            if cam_id is not None:
                index = next((i for i, c in enumerate(self._cameras) if str(c.get("id")) == str(cam_id)), -1)
                if index >= 0 and index != self.camera_combo.currentIndex():
                    # e.g. a rejected switch_camera: show (and gate for) the camera really in use
                    self.camera_combo.setCurrentIndex(index)
                    self._apply_camera(self._selected_camera())
                    self._loading = True  # _apply_camera clears it
            size = (int(cfg.get("width", 0)), int(cfg.get("height", 0)))
            res_index = next((i for i in range(self.res_combo.count()) if self._resolution(i) == size), -1)
            if res_index >= 0:
                self.res_combo.setCurrentIndex(res_index)
            for combo, value in ((self.fps_combo, cfg.get("fps")), (self.codec_combo, cfg.get("codec"))):
                index = combo.findData(value)
                if index >= 0:
                    combo.setCurrentIndex(index)
            kbps = cfg.get("bitrate_kbps")
            if isinstance(kbps, (int, float)):
                self.bitrate_spin.setValue(round(kbps / 1000))
            self._gate_stream_choices()
        finally:
            self._loading = False

    def _selected_camera(self) -> dict:
        i = self.camera_combo.currentIndex()
        return self._cameras[i] if 0 <= i < len(self._cameras) else {}

    def _resolution(self, index: int | None = None) -> tuple[int, int]:
        data = self.res_combo.itemData(self.res_combo.currentIndex() if index is None else index)
        return int(data[0]), int(data[1])

    # -- capability gating --------------------------------------------------

    def _has_focus(self) -> bool:
        return (self._cam.get("focus_min_diopters") or 0) > 0

    def _apply_camera(self, cam: dict) -> None:
        self._cam = cam if self._hello is not None else {}
        cam = self._cam
        self._loading = True
        try:
            self._gate_stream_choices()
            zoom = _range(cam, "zoom")
            if zoom:
                lo, hi = round(zoom[0] * 100), round(zoom[1] * 100)
                self.zoom.configure(lo, hi, max(lo, min(100, hi)), lambda i: i / 100, lambda r: f"{r:.2f}x")
            self.zoom.setEnabled(zoom is not None)

            self.torch_check.setChecked(False)
            self.torch_check.setEnabled(cam.get("torch") is True)
            self.af_lock_check.setChecked(False)
            self.af_lock_check.setEnabled(self._has_focus())

            ev = _range(cam, "ev")
            step = float(cam.get("ev_step") or 0) or 1.0
            if ev:
                self.exposure.configure(int(ev[0]), int(ev[1]), 0, int, lambda i: f"{i * step:+.1f} EV")
            self.exposure.setEnabled(ev is not None)
            self.ae_lock_check.setChecked(False)
            self.ae_lock_check.setEnabled(ev is not None)

            self.wb_combo.clear()
            manual_wb = cam.get("manual_wb") is True
            for mode in WB_MODES:
                if mode != "manual" or manual_wb:
                    self.wb_combo.addItem(mode.capitalize(), mode)
            self.wb_combo.setEnabled("manual_wb" in cam)
            lo, hi = KELVIN_RANGE
            self.kelvin.configure(lo // 100, hi // 100, 55, lambda i: i * 100, lambda k: f"{k} K")
            self.kelvin.setEnabled(False)

            iso = _range(cam, "iso")
            if iso:
                self.iso.configure(int(iso[0]), int(iso[1]), int(iso[0]), int, str)
            self._gate_auto(self.iso_auto, self.iso, iso is not None)

            shutter = _range(cam, "shutter_ns")
            if shutter:
                s_lo, s_hi = shutter
                self.shutter.configure(0, SHUTTER_STEPS, SHUTTER_STEPS // 2,
                                       lambda i: round(s_lo * (s_hi / s_lo) ** (i / SHUTTER_STEPS)), _fmt_shutter)
            self._gate_auto(self.shutter_auto, self.shutter, shutter is not None)

            fmin = float(cam.get("focus_min_diopters") or 0)
            if fmin > 0:
                self.focus.configure(0, FOCUS_STEPS, 0, lambda i: round(fmin * i / FOCUS_STEPS, 3), focus_label)
            self._gate_auto(self.focus_auto, self.focus, fmin > 0)

            self.stab_check.setChecked(False)
            self.stab_check.setEnabled(bool(cam.get("ois") or cam.get("eis")))
        finally:
            self._loading = False

    @staticmethod
    def _gate_auto(auto: QCheckBox, row: SliderRow, available: bool) -> None:
        auto.setChecked(True)
        auto.setEnabled(available)
        row.setEnabled(False)

    def _gate_stream_choices(self) -> None:
        """Limit resolution/fps/codec to what HELLO advertises (everything when not listed)."""
        sizes = self._cam.get("sizes")
        sizes = [s for s in sizes if isinstance(s, (list, tuple)) and len(s) == 3] if isinstance(sizes, list) else None
        if sizes:
            _set_items_enabled(self.res_combo, lambda i: any(
                (w, h) == self._resolution(i) for w, h, _ in sizes))
            res = self._resolution()
            max_fps = max((f for w, h, f in sizes if (w, h) == res), default=30)
            _set_items_enabled(self.fps_combo, lambda i: self.fps_combo.itemData(i) <= max_fps)
        else:
            _set_items_enabled(self.res_combo, lambda i: True)
            _set_items_enabled(self.fps_combo, lambda i: True)
        _set_items_enabled(self.codec_combo, lambda i: self._codec_ok(self.codec_combo.itemData(i)))

    def _codec_ok(self, codec: str) -> bool:
        """Codec listed in HELLO `codecs` and, when the camera has `codec_sizes` (per-codec sizes:
        e.g. 2160p only with HEVC), able to do the selected resolution at the selected fps."""
        codecs = (self._hello or {}).get("codecs")
        if isinstance(codecs, list) and codecs and codec not in codecs:
            return False
        per_codec = self._cam.get("codec_sizes")
        if not isinstance(per_codec, dict):
            return True
        sizes = per_codec.get(codec)
        if not isinstance(sizes, list):
            return False
        res, fps = self._resolution(), self.fps_combo.currentData()
        return any(isinstance(s, (list, tuple)) and len(s) == 3 and (s[0], s[1]) == res and s[2] >= fps
                   for s in sizes)

    def _reset_stream_widgets(self) -> None:
        self.res_combo.setCurrentIndex(self.res_combo.findText(DEFAULT_STREAM["res"], Qt.MatchFlag.MatchStartsWith))
        self.fps_combo.setCurrentIndex(self.fps_combo.findData(DEFAULT_STREAM["fps"]))
        self.bitrate_spin.setValue(DEFAULT_STREAM["mbps"])
        self.codec_combo.setCurrentIndex(self.codec_combo.findData(DEFAULT_STREAM["codec"]))

    # -- user changes -> commands -------------------------------------------

    def _send(self, cmd: dict) -> None:
        if not self._loading and self._hello is not None:
            self.command.emit(cmd)

    def _on_camera_selected(self, _index: int) -> None:
        if self._loading:
            return
        cam = self._selected_camera()
        self._send({"cmd": "switch_camera", "id": cam.get("id")})
        self._apply_camera(cam)

    def _on_res_changed(self, _index: int) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            self._gate_stream_choices()
        finally:
            self._loading = False
        self._stream_changed()

    def _stream_changed(self, *_args) -> None:
        if not self._loading:
            self._stream_debounce.trigger()

    def _send_stream(self) -> None:
        w, h = self._resolution()
        self._send({"cmd": "stream", "width": w, "height": h, "fps": self.fps_combo.currentData(),
                    "bitrate_kbps": self.bitrate_spin.value() * 1000, "codec": self.codec_combo.currentData()})

    def _on_wb_changed(self, _index: int) -> None:
        manual = self.wb_combo.currentData() == "manual"
        self.kelvin.setEnabled(manual and self.wb_combo.isEnabled())
        self._send_wb()

    def _send_wb(self) -> None:
        mode = self.wb_combo.currentData()
        if mode is None:
            return
        cmd = {"cmd": "wb", "mode": mode}
        if mode == "manual":
            cmd["kelvin"] = self.kelvin.value()
        self._send(cmd)

    def _send_iso(self) -> None:
        self._send({"cmd": "iso", "value": None if self.iso_auto.isChecked() else self.iso.value()})

    def _send_shutter(self) -> None:
        self._send({"cmd": "shutter", "ns": None if self.shutter_auto.isChecked() else self.shutter.value()})

    def show_phone_focus(self, diopters: float | None) -> None:
        """The phone's STATUS `focus_diopters` (None = autofocus): mirror it without sending anything back,
        unless the user is changing the focus here (or did in the last 2 s, which the phone has yet to echo)."""
        fmin = float(self._cam.get("focus_min_diopters") or 0)
        if fmin <= 0 or self.focus.busy() or time.monotonic() < self._focus_local_until:
            return
        self._loading = True
        try:
            self.focus_auto.setChecked(diopters is None)
            if diopters is not None:
                self.focus.set_silently(max(0, min(FOCUS_STEPS, round(float(diopters) / fmin * FOCUS_STEPS))))
        finally:
            self._loading = False

    def _send_focus(self) -> None:
        if not self._loading:
            self._focus_local_until = time.monotonic() + 2.0
        self._send({"cmd": "focus_distance",
                    "diopters": None if self.focus_auto.isChecked() else self.focus.value()})

    def _emit_transform(self, *_args) -> None:
        self.transform_changed.emit(*self.transform())


class BandPicker:
    """One effects section whose sliders exist per band (colour mix: 8 colours; grading: 4 tone
    regions): a row of band buttons and one slider per property, showing the selected band.
    All values live in `values` (Adjustments field -> value); every slider move is stored at
    once for the band shown, and switching band first sends any change still in its debounce."""

    def __init__(self, panel: "ControlPanel", sliders: list, form: QFormLayout):
        self._panel = panel
        self.section = sliders[0].section
        self._prefix = sliders[0].key.split("_", 1)[0]
        self.values = {sl.key: 0.0 for sl in sliders}
        self.bands = list(dict.fromkeys(sl.band for sl in sliders))
        self.band = self.bands[0]
        names = {b: n for b, n, *_ in (MIX_BANDS + GRADE_REGIONS)}
        track = set_props(QFrame(), role="segmented")
        grid = QGridLayout(track)
        grid.setContentsMargins(3, 3, 3, 3)
        grid.setSpacing(2)
        group = QButtonGroup(panel)
        group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        self._names = names
        for i, band in enumerate(self.bands):
            b = set_props(QPushButton(names[band]), segment=True)
            b.setCheckable(True)
            b.clicked.connect(lambda _checked=False, k=band: self.select(k))
            group.addButton(b)
            self.buttons[band] = b
            grid.addWidget(b, i // 4, i % 4)
        self.buttons[self.band].setChecked(True)
        form.addRow(track)
        self.rows: dict[str, SliderRow] = {}
        for sl in sliders:
            if sl.band != self.band:
                continue
            row = panel._effect_row()
            row.slider.setProperty("picker", self.section)
            row.slider.setProperty("prop", sl.prop)
            row.slider.valueChanged.connect(lambda _pos, p=sl.prop: self._store(p))
            self.rows[sl.prop] = row
            form.addRow(sl.label, row)

    def key(self, prop: str, band: str | None = None) -> str:
        return f"{self._prefix}_{band or self.band}_{prop}"

    def _store(self, prop: str) -> None:
        self.values[self.key(prop)] = float(self.rows[prop].value())
        self._mark()

    def _mark(self) -> None:
        for band, button in self.buttons.items():
            used = any(self.values[self.key(p, band)] for p in self.rows)
            button.setText(f"{self._names[band]} •" if used else self._names[band])

    def select(self, band: str) -> None:
        pending = any(row._debounce.pending for row in self.rows.values())
        for row in self.rows.values():
            row._debounce.cancel()
        if pending:
            self._panel.effects_changed.emit(self._panel.effects())
        self.band = band
        self.buttons[band].setChecked(True)
        self._show()

    def _show(self) -> None:
        for prop, row in self.rows.items():
            key = self.key(prop)
            ControlPanel._configure_effect(row, SLIDERS_BY_KEY[key], self.values[key])
        self._mark()

    def load(self, adj: Adjustments) -> None:
        for key in self.values:
            self.values[key] = getattr(adj, key)
        self._show()


class HeatSection:
    """The Heat section of the Effects card (heat.py): an on/off switch, then (only while on) the
    palette list and the Centre, Width and Blend sliders. Duck-types BandPicker (`values`, `load`)
    for the switch and the palette; the sliders are ordinary effect sliders."""

    def __init__(self, panel: "ControlPanel", form: QFormLayout):
        self._panel = panel
        self._form = form
        self.values = {"heat": 0.0, "heat_palette": 0.0}
        self.check = QCheckBox("Thermal camera look")
        self.check.setToolTip(heat.HINT)
        self.check.toggled.connect(self._on_toggled)
        form.addRow(self.check)
        self.hint = set_props(QLabel(heat.HINT), role="hint")
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        self.palette = QComboBox()
        self.palette.setIconSize(QSize(32, 12))
        for i, name in enumerate(heat.NAMES):
            self.palette.addItem(_palette_icon(i), name, i)
        self.palette.currentIndexChanged.connect(self._on_palette)
        form.addRow("Palette", self.palette)
        self.rows: dict[str, SliderRow] = {}
        for key in ("heat_centre", "heat_width", "heat_blend"):
            sl = SLIDERS_BY_KEY[key]
            row = panel._effect_row()
            row.slider.setProperty("effect", key)
            panel.effect_sliders[key] = row
            self.rows[key] = row
            form.addRow(sl.label, row)
        self._show()

    def settings_visible(self) -> bool:
        return self._form.isRowVisible(self.palette)

    def _show(self, everything: bool = False) -> None:
        on = everything or bool(self.values["heat"])
        for w in (self.palette, *self.rows.values()):
            self._form.setRowVisible(w, on)

    def _on_toggled(self, on: bool) -> None:
        self.values["heat"] = 1.0 if on else 0.0
        self._show()
        self._panel.effects_changed.emit(self._panel.effects())

    def _on_palette(self, index: int) -> None:
        self.values["heat_palette"] = float(max(0, index))
        self._panel.effects_changed.emit(self._panel.effects())

    def load(self, adj: Adjustments) -> None:
        self.values = {"heat": 1.0 if adj.heat else 0.0, "heat_palette": float(adj.heat_palette)}
        for w in (self.check, self.palette):
            w.blockSignals(True)
        self.check.setChecked(bool(adj.heat))
        self.palette.setCurrentIndex(int(adj.heat_palette))
        for w in (self.check, self.palette):
            w.blockSignals(False)
        self._show()


def _palette_icon(index: int, w: int = 32, h: int = 12) -> QIcon:
    """A strip of the palette, dark to bright."""
    pix = QPixmap(w, h)
    table = heat.palette_table(index, w)
    p = QPainter(pix)
    for x, (r, g, b) in enumerate(table):
        p.setPen(QColor.fromRgbF(float(r), float(g), float(b)))
        p.drawLine(x, 0, x, h - 1)
    p.end()
    return QIcon(pix)


class DepthSection:
    """The Depth section of the Effects card (depth.py): an on/off switch and a status line, then (only
    while on) Depth view / Depth fog and that mode's settings. Duck-types BandPicker (`values`, `load`)
    for the switch and the lists; the sliders are ordinary effect sliders."""

    LIST_KEYS = ("depth", "depth_mode", "depth_palette", "depth_fog_colour")
    VIEW_KEYS = ("depth_blend",)
    FOG_KEYS = ("depth_fog", "depth_distance")
    BLUR_KEYS = ("depth_blur",)  # plus Distance (where the background starts)
    MODE_KEYS = {depth.VIEW: VIEW_KEYS, depth.FOG: FOG_KEYS, depth.BLUR: ("depth_distance",) + BLUR_KEYS}

    def __init__(self, panel: "ControlPanel", form: QFormLayout):
        self._panel = panel
        self._form = form
        self.values = {k: 0.0 for k in self.LIST_KEYS}
        self.check = QCheckBox("Depth effect (AI)")
        self.check.setToolTip(depth.HINT)
        self.check.toggled.connect(self._on_toggled)
        form.addRow(self.check)
        self.hint = set_props(QLabel(depth.HINT), role="hint")
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        self.status = set_props(QLabel(""), role="hint")  # the model: downloading, starting, GPU / CPU
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.status)
        self.mode = Segmented()
        for label, mode in depth.MODES:
            self.mode.addItem(label, mode)
        self.mode.setToolTip("Depth view: near is warm, far is cool. Depth fog: far parts fade into a colour. "
                             "Background blur: far parts go soft, like a big camera lens.")
        self.mode.currentIndexChanged.connect(lambda i: self._on_list("depth_mode", i))
        form.addRow(self.mode)
        self.palette = QComboBox()
        self.palette.setIconSize(QSize(32, 12))
        for i, (name, heat_index) in enumerate(depth.PALETTES):
            self.palette.addItem(_palette_icon(heat_index), name, i)
        self.palette.currentIndexChanged.connect(lambda i: self._on_list("depth_palette", i))
        form.addRow("Palette", self.palette)
        self.fog_colour = QComboBox()
        self.fog_colour.setIconSize(QSize(16, 12))
        for i, (name, rgb) in enumerate(depth.FOG_COLOURS):
            self.fog_colour.addItem(name, i)
            if rgb is not None:
                pix = QPixmap(16, 12)
                pix.fill(QColor.fromRgbF(*rgb))
                self.fog_colour.setItemIcon(i, QIcon(pix))
        self.fog_colour.currentIndexChanged.connect(lambda i: self._on_list("depth_fog_colour", i))
        self.rows: dict[str, SliderRow] = {}
        for key in self.VIEW_KEYS + self.FOG_KEYS + self.BLUR_KEYS:
            sl = SLIDERS_BY_KEY[key]
            row = panel._effect_row()
            row.slider.setProperty("effect", key)
            panel.effect_sliders[key] = row
            self.rows[key] = row
            form.addRow(sl.label, row)
        form.addRow("Fog colour", self.fog_colour)
        self._show()

    def settings_visible(self) -> bool:
        return self._form.isRowVisible(self.mode)

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self._show()

    def _show(self, everything: bool = False) -> None:
        on = everything or bool(self.values["depth"])
        mode = int(self.values["depth_mode"])
        self._form.setRowVisible(self.status, everything or bool(self.status.text()))
        self._form.setRowVisible(self.mode, on)
        for w, visible in ((self.palette, mode == depth.VIEW), (self.fog_colour, mode == depth.FOG)):
            self._form.setRowVisible(w, on and (everything or visible))
        shown = self.MODE_KEYS.get(mode, ())
        for key, row in self.rows.items():
            self._form.setRowVisible(row, on and (everything or key in shown))

    def _on_toggled(self, on: bool) -> None:
        self.values["depth"] = 1.0 if on else 0.0
        self._show()
        self._panel.effects_changed.emit(self._panel.effects())

    def _on_list(self, key: str, index: int) -> None:
        self.values[key] = float(max(0, index))
        self._show()
        self._panel.effects_changed.emit(self._panel.effects())

    def load(self, adj: Adjustments) -> None:
        self.values = {k: float(getattr(adj, k)) for k in self.LIST_KEYS}
        self.values["depth"] = 1.0 if adj.depth else 0.0
        widgets = (self.check, self.mode, self.palette, self.fog_colour)
        for w in widgets:
            w.blockSignals(True)
        self.check.setChecked(bool(adj.depth))
        self.mode.setCurrentIndex(max(0, self.mode.findData(int(adj.depth_mode))))
        self.palette.setCurrentIndex(int(adj.depth_palette))
        self.fog_colour.setCurrentIndex(int(adj.depth_fog_colour))
        for w in widgets:
            w.blockSignals(False)
        self._show()
