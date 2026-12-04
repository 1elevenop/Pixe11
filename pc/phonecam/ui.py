"""EyeX1 desktop window: logo, source (phone / webcam / image) and the virtual camera switch
(left), preview (centre), camera controls (right, see controls.py) and a status bar.

Pipeline and discovery callbacks arrive on worker threads; `_Bridge` re-emits them as Qt
signals so every widget update happens on the GUI thread.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QIcon,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QRegularExpressionValidator,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .controls import ControlPanel
from .discovery import FoundPhone, PhoneBrowser
from .colour import ColourBaker, ColourState
from .effects import SLIDERS, Adjustments, film_processor
from .looks import LOOKS_BY_KEY
from .lut import CubeError, CubeLut, load_cube
from . import audio, gpu
from .pipeline import AUDIO_DEVICE, Pipeline, preview_to_stream, unzoom
from .presets import Preset, PresetError, PresetStore, apply as apply_preset, check_name, from_adjustments, safe_stem
from .sources import WebcamSource, list_webcams, media_source
from . import theme
from .settings_panel import SettingsPanel, gear_icon
from .theme import ASSETS_DIR, glow, mono, qcolor, set_props
from .usage import UsageTimer, format_duration, history_from_json, history_to_json
from .vcam import apps_hint
from .widgets import Card, Segmented

log = logging.getLogger("phonecam.ui")
LOW_BATTERY = 20  # % at or below which the phone battery line turns red (when not charging)

APP_NAME = "EyeX1"
DEFAULT_PORT = 4747
SOURCES = [("phone", "Phone"), ("webcam", "Webcam"), ("image", "File")]
FADE_S = 0.25
ASPECTS = [("Source", 0.0), ("16:9", 16 / 9), ("4:3", 4 / 3), ("1:1", 1.0), ("9:16", 9 / 16)]
IMAGE_FILTER = ("Images and videos (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.mov *.m4v *.mkv *.webm *.avi *.wmv);;"
                "Images (*.png *.jpg *.jpeg *.bmp *.webp *.gif);;Videos (*.mp4 *.mov *.m4v *.mkv *.webm *.avi *.wmv);;"
                "All files (*)")
STATE_TEXT = {
    "connecting": "Connecting...",
    "streaming": "Streaming",
    "reconnecting": "Connection lost - reconnecting...",
    "auth_failed": "Wrong code - check the code shown on the phone",
    "rate_limited": "Too many wrong codes - pairing is locked on the phone for now",
    "stopped": "Disconnected",
    "source_failed": "Stopped",
}

_AUTH_FAILURES = ("auth_failed", "rate_limited")
_GAVE_UP = (*_AUTH_FAILURES, "source_failed")  # the source ended by itself: free everything



def mic_hint(cable: bool, mic: str | None) -> str:
    """Card 02's line telling the user which microphone to pick in their call app."""
    if not cable:
        return audio.VBCABLE_MISSING
    name = f"\"{mic}\"" if mic else "the VB-Cable recording device"
    return (f"Phone mic: in Zoom, Teams or Discord choose the microphone {name}. "
            "A \"… Hands-Free\" mic is the phone's Bluetooth link, not EyeX1.")


def parse_address(text: str) -> tuple[str, int] | None:
    """'host' or 'host:port' -> (host, port); port defaults to 4747."""
    text = text.strip()
    if not text:
        return None
    host, sep, port = text.rpartition(":")
    if not sep or ":" in host:  # no port given (or a bare IPv6 address)
        return text, DEFAULT_PORT
    if not port.isdigit() or not 0 < int(port) < 65536 or not host:
        return None
    return host, int(port)


class _Bridge(QObject):
    """Thread-safe hand-off of worker-thread callbacks to the GUI thread."""

    preview = Signal()
    stats = Signal(object)
    message = Signal(str)
    hello = Signal(object)
    config = Signal(object)
    state = Signal(str)
    phones = Signal(object)
    colour_ready = Signal(int, object, bool)  # (request number, NV12Tables or None, failed?)
    film_ready = Signal(int, object)  # (request number, looks.LookProcessor or None)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None

    def post_preview(self, img: np.ndarray) -> None:
        """Keep only the newest frame; signal only when the GUI has taken the previous one,
        so a busy GUI thread never builds a backlog of frames."""
        with self._lock:
            pending = self._frame is not None
            self._frame = img
        if not pending:
            self.preview.emit()

    def take_preview(self) -> np.ndarray | None:
        with self._lock:
            img, self._frame = self._frame, None
        return img


class PreviewWidget(QWidget):
    """Draws the latest RGB frame, aspect kept; a click emits normalized image coords."""

    clicked = Signal(float, float)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._img: QImage | None = None
        self._buf: np.ndarray | None = None  # keeps the QImage's memory alive
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._mascot = QImage(str(ASSETS_DIR / "mascot-figure.png"))  # shown while there is no video
        self.setCursor(Qt.CursorShape.CrossCursor)

    def has_frame(self) -> bool:
        return self._img is not None

    def set_frame(self, img: np.ndarray) -> None:
        buf = np.ascontiguousarray(img)
        h, w, _ = buf.shape
        self._buf = buf
        self._img = QImage(buf.data, w, h, buf.strides[0], QImage.Format.Format_RGB888)
        self.update()

    def clear(self) -> None:
        self._img = self._buf = None
        self.update()

    def _image_rect(self) -> QRectF | None:
        if self._img is None:
            return None
        iw, ih = self._img.width(), self._img.height()
        scale = min(self.width() / iw, self.height() / ih)
        w, h = iw * scale, ih * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), qcolor("surface"))
        rect = self._image_rect()
        if rect is None:
            text_rect = self.rect()
            if not self._mascot.isNull() and self.height() >= 260:
                h = min(160, self.height() // 3)
                w = h * self._mascot.width() / self._mascot.height()
                top = (self.height() - h - 36) / 2
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.setOpacity(0.85)
                p.drawImage(QRectF((self.width() - w) / 2, top, w, h), self._mascot)
                p.setOpacity(1.0)
                text_rect = self.rect().adjusted(0, int(top + h + 12), 0, 0)
                text_rect.setHeight(24)
            p.setPen(qcolor("text_3"))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "No video")
        else:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(rect, self._img)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        rect = self._image_rect()
        pos: QPointF = event.position()
        if rect is not None and rect.contains(pos) and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit((pos.x() - rect.x()) / rect.width(), (pos.y() - rect.y()) / rect.height())


def default_presets_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "EyeX1" / "presets"


class MainWindow(QMainWindow):
    def __init__(self, pipeline: Pipeline | None = None, browser_factory=PhoneBrowser,
                 settings: QSettings | None = None, presets_dir: Path | None = None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "eyex1-icon.png")))
        self.resize(1500, 820)
        self._pipeline = pipeline if pipeline is not None else Pipeline()
        self._pipeline.fade_s = FADE_S  # effect, look and zoom changes ease in instead of jumping
        self._settings = settings if settings is not None else QSettings("PhoneCam", "PhoneCam")
        theme.restyle(self._settings.value("ui/theme", "dark", type=str),
                      self._settings.value("ui/accent", theme.DEFAULT_ACCENT, type=str))
        self.usage = UsageTimer(history_from_json(self._settings.value("usage/history", "", type=str)))
        self.presets = PresetStore(presets_dir if presets_dir is not None else default_presets_dir())
        self.presets.refresh()
        self._connected = False
        self._last_state = "stopped"

        self._bridge = _Bridge(self)
        self._bridge.preview.connect(self._on_preview)
        self._bridge.stats.connect(self._on_stats)
        self._bridge.message.connect(self._on_message)
        self._bridge.hello.connect(self._on_hello)
        self._bridge.config.connect(self._on_config)
        self._bridge.state.connect(self._on_state)
        self._bridge.phones.connect(self._on_phones)
        self._bridge.colour_ready.connect(self._on_colour_ready)
        self._bridge.film_ready.connect(self._on_film_ready)
        self._pipeline.on_preview = self._bridge.post_preview
        self._pipeline.on_stats = self._bridge.stats.emit
        self._pipeline.on_message = self._bridge.message.emit
        self._pipeline.on_hello = self._bridge.hello.emit
        self._pipeline.on_stream_config = self._bridge.config.emit
        self._pipeline.on_state = self._bridge.state.emit

        central = QWidget()
        central.setObjectName("central")
        layout = QHBoxLayout(central)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        layout.addWidget(self._build_left())
        self.preview = PreviewWidget()
        self.preview.clicked.connect(self._on_preview_clicked)
        layout.addWidget(self.preview, 1)
        self.controls = ControlPanel()
        self.controls.command.connect(self._send_control)
        self.controls.transform_changed.connect(self._pipeline.set_transform)
        self.controls.transform_changed.connect(self._save_transform)
        self.controls.set_transform(self._settings.value("output/mirror", False, type=bool),
                                    self._settings.value("output/flip", False, type=bool),
                                    self._settings.value("output/rotate", 0, type=int))
        self.controls.auto_rotate_changed.connect(self._pipeline.set_auto_rotate)
        self.controls.auto_rotate_changed.connect(lambda on: self._settings.setValue("output/auto_rotate", on))
        self.controls.set_auto_rotate(self._settings.value("output/auto_rotate", True, type=bool))
        self._cube: CubeLut | None = None  # the loaded .cube LUT
        self._cube_name = ""
        self._cube_loads = 0  # identifies each load for the colour cache
        self._colour_baker = ColourBaker()
        self._colour_request = 0
        self._colour_busy = False
        self._colour_target: ColourState | None = None  # the colours on the video (or being baked)
        self._film_request = 0
        self._film_busy = False
        self._film_pending = False
        self._film_target: tuple | None = None
        self._colour_pending = False
        self._restoring = True  # no colour bakes until every saved setting is back (one bake at the end)
        self.controls.lut_load_requested.connect(self._choose_lut)
        self.controls.lut_clear_requested.connect(self._clear_lut)
        self.controls.lut_strength_changed.connect(self._on_lut_strength)
        self.controls.set_lut_strength_pct(self._settings.value("output/lut_strength", 100, type=int))
        self.controls.look_selected.connect(self.select_look)
        self.controls.look_strength_changed.connect(self._on_look_strength)
        self.controls.set_look_strength_pct(self._settings.value("look/strength", 100, type=int))
        self.controls.effects_changed.connect(self.apply_effects)
        self.controls.preset_selected.connect(self._on_preset_selected)
        self.controls.preset_save_as.connect(self._on_preset_save_as)
        self.controls.preset_save.connect(self._on_preset_save)
        self.controls.preset_rename.connect(self._on_preset_rename)
        self.controls.preset_delete.connect(self._on_preset_delete)
        self.controls.preset_export.connect(self._on_preset_export)
        self.controls.preset_import.connect(self._on_preset_import)
        scroll = QScrollArea()
        scroll.setWidget(self.controls)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._controls_scroll = scroll  # its width is set by _fit_controls once every setting is restored
        layout.addWidget(scroll)
        self.setCentralWidget(central)
        self._restore_cards()
        self._build_status_bar()
        self._update_buttons()
        self.set_vcam_enabled(self._settings.value("vcam/enabled", True, type=bool))
        self.set_output_quality(self._settings.value("output/max_height", 0, type=int))
        self.quality_seg.currentIndexChanged.connect(lambda _i: self.set_output_quality(self.quality_seg.currentData()))
        self.set_output_aspect(self._settings.value("output/aspect", "Source", type=str))
        self.aspect_seg.currentIndexChanged.connect(lambda _i: self.set_output_aspect(self.aspect_seg.currentData()))
        self.set_gpu_enabled(self._settings.value("output/gpu", True, type=bool))
        self.gpu_check.toggled.connect(self.set_gpu_enabled)
        lut_path = self._settings.value("output/lut_path", "", type=str)
        if lut_path:
            self.load_lut(lut_path)
        self.select_look(self._settings.value("look/key", "", type=str))
        saved = Adjustments()
        for sl in SLIDERS:
            saved = saved.with_value(sl.key, self._settings.value(f"effects/{sl.key}", 0.0, type=float))
        self.controls.set_effects(saved)
        remembered = self._settings.value("effects/preset", "", type=str)
        self._refresh_presets(remembered if self.presets.get(remembered) is not None else "")
        self._restoring = False
        self._fit_controls()
        self._update_colour()  # one bake for the restored LUT, look and effects together
        self._update_film()

        self._browser = browser_factory(self._bridge.phones.emit)
        self._browser.start()

    # -- construction ---------------------------------------------------

    def _fit_controls(self) -> None:
        """The right-hand panel as wide as its content needs, with combos that don't grow later."""
        scroll = self._controls_scroll
        for combo in self.controls.findChildren(QComboBox):
            # Qt's default sizes a combo to its longest entry when first shown (long preset or camera
            # names), which widened the panel past this fixed width and clipped every row
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
        self.controls.ensurePolished()
        scroll.setFixedWidth(self.controls.sizeHint().width() + scroll.verticalScrollBar().sizeHint().width()
                             + 2 * scroll.frameWidth())

    def cards(self) -> list[Card]:
        return sorted(self.centralWidget().findChildren(Card), key=lambda card: card.index)

    def _restore_cards(self) -> None:
        """Open/closed state of every card, remembered under `cards/<key>` (default open)."""
        for card in self.cards():
            name = f"cards/{card.key}"
            card.set_expanded(self._settings.value(name, True, type=bool), animate=False)
            card.toggled.connect(lambda on, name=name: self._settings.setValue(name, on))

    def _build_left(self) -> QWidget:
        wrap = QWidget()
        wrap.setFixedWidth(280)
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(16)
        outer.addLayout(self._build_brand())
        outer.addWidget(self._build_source())
        outer.addWidget(self._build_vcam())
        outer.addStretch(1)
        scroll = QScrollArea()  # scrolls instead of squeezing the cards when the window is short
        scroll.setWidget(wrap)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(wrap.width() + scroll.verticalScrollBar().sizeHint().width())
        return scroll

    def _build_brand(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 0, 0)
        row.setSpacing(10)
        self.logo_label = QLabel()
        row.addWidget(glow(self.logo_label, radius=32, strength=235))
        row.addWidget(glow(set_props(QLabel(APP_NAME), role="brand"), radius=24, strength=225))
        self._paint_logo()
        row.addStretch(1)
        return row

    def _build_source(self) -> Card:
        box = Card(1, "Source")
        lay = box.body
        self.source_seg = Segmented()
        for key, label in SOURCES:
            self.source_seg.addItem(label, key)
        lay.addWidget(self.source_seg)
        self.source_pages = QStackedWidget()
        self.source_pages.addWidget(self._build_phone_page())
        self.source_pages.addWidget(self._build_webcam_page())
        self.source_pages.addWidget(self._build_image_page())
        lay.addWidget(self.source_pages)
        saved = self._settings.value("source/mode", "phone", type=str)
        self.source_seg.setCurrentIndex(max(0, self.source_seg.findData(saved)))
        self.source_pages.setCurrentIndex(self.source_seg.currentIndex())
        self.source_seg.currentIndexChanged.connect(self._on_source_mode)
        buttons = QHBoxLayout()
        self.connect_button = glow(set_props(QPushButton(), role="primary"), radius=24, strength=210)
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button = QPushButton()
        self.disconnect_button.clicked.connect(self._disconnect)
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.disconnect_button)
        lay.addLayout(buttons)
        self.state_label = set_props(QLabel(STATE_TEXT["stopped"]), role="secondary")
        self.state_label.setWordWrap(True)
        self.message_label = set_props(QLabel(), role="error")
        self.message_label.setWordWrap(True)
        self.phone_battery_label = mono(QLabel())  # the connected phone's battery, under the state
        self.phone_battery_label.hide()
        self.phone_battery_label.setWordWrap(True)
        lay.addWidget(self.state_label)
        lay.addWidget(self.phone_battery_label)
        lay.addWidget(self.message_label)
        self._label_buttons()
        return box

    def _build_phone_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(set_props(QLabel("Found on this network"), role="secondary"))
        self.phone_list = mono(QListWidget())
        self.phone_list.setMinimumHeight(72)  # room for two phones; short, so card 02 fits without scrolling
        self.phone_list.setMaximumHeight(120)
        self.phone_list.itemClicked.connect(self._on_phone_clicked)
        self.phone_list.itemDoubleClicked.connect(lambda item: (self._on_phone_clicked(item), self._connect()))
        lay.addWidget(self.phone_list, 1)
        form = QFormLayout()
        self.address_edit = mono(QLineEdit(self._settings.value("host", "", type=str)))
        self.address_edit.setPlaceholderText(f"IP or IP:port (port {DEFAULT_PORT})")
        self.code_edit = mono(QLineEdit(self._settings.value("code", "", type=str)))
        self.code_edit.setPlaceholderText("4-digit code")
        self.code_edit.setMaxLength(4)
        self.code_edit.setValidator(QRegularExpressionValidator(r"\d{0,4}", self.code_edit))
        self.code_edit.returnPressed.connect(self._connect)
        form.addRow("Address", self.address_edit)
        form.addRow("Code", self.code_edit)
        lay.addLayout(form)
        return page

    def _build_webcam_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        hint = set_props(QLabel("A camera on this PC, through the LUT and output settings"), role="secondary")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.webcam_combo = QComboBox()
        lay.addWidget(self.webcam_combo)
        refresh = QPushButton("Refresh list")
        refresh.clicked.connect(self._refresh_webcams)
        lay.addWidget(refresh)
        lay.addStretch(1)
        self._refresh_webcams()
        return page

    def _build_image_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        hint = set_props(QLabel("An image, video or GIF as the camera picture (no phone needed; videos loop, without sound)"), role="secondary")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.image_label = mono(QLabel())
        self.image_label.setWordWrap(True)
        lay.addWidget(self.image_label)
        choose = QPushButton("Choose image or video...")
        choose.clicked.connect(self._choose_image)
        lay.addWidget(choose)
        lay.addStretch(1)
        self._show_image_name()
        return page

    def _build_vcam(self) -> Card:
        box = Card(2, "Virtual camera")
        hint = set_props(QLabel(apps_hint(APP_NAME)), role="secondary")
        hint.setWordWrap(True)
        box.add(hint)
        cable = audio.cable_present(AUDIO_DEVICE)
        self.mic_hint = set_props(QLabel(mic_hint(cable, audio.mic_name() if cable else None)),
                                  role="secondary" if cable else "error")
        self.mic_hint.setWordWrap(True)
        self.mic_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.add(self.mic_hint)
        self.vcam_button = QPushButton()
        self.vcam_button.clicked.connect(lambda: self.set_vcam_enabled(not self._pipeline.vcam_enabled))
        box.add(self.vcam_button)
        form = QFormLayout()
        self.quality_seg = Segmented()
        self.quality_seg.addItem("Source", 0)
        self.quality_seg.addItem("720p", 720)
        self.quality_seg.setToolTip("720p sends a smaller picture to the virtual camera, whatever the source "
                                    "size: less work for the PC and the call")
        form.addRow("Quality", self.quality_seg)
        self.aspect_seg = QComboBox()  # five shapes don't fit a segmented row in this column
        self.aspect_seg.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.aspect_seg.setMinimumContentsLength(12)
        for label, _ratio in ASPECTS:
            self.aspect_seg.addItem("No bars (source shape)" if label == "Source" else label, label)
        self.aspect_seg.setToolTip("Black bars around the picture so the camera has this shape "
                                   "(most call apps crop to their own shape anyway)")
        form.addRow("Shape", self.aspect_seg)
        box.add(form)
        self.gpu_check = QCheckBox("Hardware acceleration (GPU)")
        if gpu.ready():
            self.gpu_check.setToolTip("Look effects on the graphics card. Off: on the processor")
        else:
            self.gpu_check.setEnabled(False)
            self.gpu_check.setToolTip("No usable GPU (OpenGL 3.3) here: effects run on the processor")
        box.add(self.gpu_check)
        return box

    def set_output_quality(self, max_h: int) -> None:
        """0 = the source size, 720 = at most 720p; remembered."""
        max_h = 720 if max_h == 720 else 0
        self.quality_seg.blockSignals(True)
        self.quality_seg.setCurrentIndex(self.quality_seg.findData(max_h))
        self.quality_seg.blockSignals(False)
        self._pipeline.set_output_max(max_h or None)
        self._settings.setValue("output/max_height", max_h)

    def set_output_aspect(self, name: str) -> None:
        """Letterbox the output to "16:9", "4:3", "1:1" or "9:16"; "Source" = no bars. Remembered."""
        ratios = dict(ASPECTS)
        name = name if name in ratios else "Source"
        self.aspect_seg.blockSignals(True)
        self.aspect_seg.setCurrentIndex(self.aspect_seg.findData(name))
        self.aspect_seg.blockSignals(False)
        self._pipeline.set_aspect(ratios[name] or None)
        self._settings.setValue("output/aspect", name)

    def set_gpu_enabled(self, on: bool) -> None:
        """The Hardware acceleration switch; remembered."""
        self.gpu_check.blockSignals(True)
        self.gpu_check.setChecked(bool(on) and gpu.ready())
        self.gpu_check.blockSignals(False)
        gpu.set_enabled(on)
        self._settings.setValue("output/gpu", bool(on))

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        self.fps_label, self.mbps_label, self.decode_label = QLabel(), QLabel(), QLabel()
        self.battery_label, self.temp_label = QLabel(), QLabel()
        self.vcam_label, self.audio_label = QLabel(), QLabel()
        for w in (self.fps_label, self.mbps_label, self.decode_label, self.battery_label,
                  self.temp_label, self.vcam_label, self.audio_label):
            bar.addWidget(w)
        self.usage_icon = QLabel()
        self.usage_icon.setPixmap(theme.tinted_icon("timer", size=16))
        bar.addPermanentWidget(self.usage_icon)
        self.usage_label = set_props(QLabel(), role="value")
        self.usage_label.setToolTip("How long EyeX1 has been delivering the camera, the phone mic or both")
        bar.addPermanentWidget(self.usage_label)
        self.settings_button = QPushButton()
        self.settings_button.setIcon(gear_icon(qcolor("accent")))
        glow(self.settings_button, radius=18, strength=210)
        self.settings_button.setToolTip("Settings: theme, accent colour, usage history")
        self.settings_button.setAccessibleName("Settings")
        self.settings_button.setFixedSize(32, 26)
        set_props(self.settings_button, role="icon")
        self.settings_button.clicked.connect(self.show_settings)
        bar.addPermanentWidget(self.settings_button)
        self.settings_panel = SettingsPanel(self)
        self.settings_panel.theme_changed.connect(lambda mode: self.set_theme(mode, None))
        self.settings_panel.accent_changed.connect(lambda accent: self.set_theme(None, accent))
        self.settings_panel.clear_history.connect(self._clear_usage)
        self._usage_tick = QTimer(self)
        self._usage_tick.setInterval(1000)
        self._usage_tick.timeout.connect(self._show_usage)
        self._usage_tick.start()
        self._show_usage()
        self._reset_stats()

    # -- settings: theme, accent, usage timer --------------------------------

    def _paint_logo(self) -> None:
        """The mascot logo with its X1X in the accent: top-left, window icon, settings popup."""
        img = theme.accent_logo(ASSETS_DIR / "eyex1-icon.png")
        if img.isNull():
            return
        self.setWindowIcon(QIcon(QPixmap.fromImage(img)))
        pix = QPixmap.fromImage(img).scaledToHeight(80, Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(2.0)  # 40 px tall, sharp on HiDPI screens
        self.logo_label.setPixmap(pix)

    def _paint_accent_art(self) -> None:
        """Everything drawn in the accent that a stylesheet can't colour: logo, icons."""
        self._paint_logo()
        for card in self.cards():
            card.refresh_icon()
        if hasattr(self, "settings_button"):
            self.settings_button.setIcon(gear_icon(qcolor("accent")))
            self.usage_icon.setPixmap(theme.tinted_icon("timer", size=16))
            self.settings_panel.refresh_art()

    def show_settings(self) -> None:
        self.settings_panel.set_state(theme.current_mode(), theme.COLORS["accent"])
        self._show_usage()
        self.settings_panel.set_usage(self.usage_label.text(), self.usage.history)
        corner = self.settings_button.mapToGlobal(QPoint(self.settings_button.width(), 0))
        self.settings_panel.popup_at(corner)

    def set_theme(self, mode: str | None, accent: str | None) -> None:
        """Dark/Light and the accent colour, applied live and remembered; None keeps the current one."""
        mode = mode or theme.current_mode()
        accent = theme.normalise_accent(accent or theme.COLORS["accent"])
        theme.restyle(mode, accent)
        self._settings.setValue("ui/theme", theme.current_mode())
        self._settings.setValue("ui/accent", accent)
        self.settings_panel.set_state(theme.current_mode(), accent)
        self._paint_accent_art()
        self.preview.update()

    def _update_usage(self, camera: bool, mic: bool) -> None:
        if self.usage.update(camera, mic) is not None:
            self._save_usage()
        self._show_usage()

    def _stop_usage(self) -> None:
        if self.usage.stop() is not None:
            self._save_usage()
        self._show_usage()

    def _save_usage(self) -> None:
        self._settings.setValue("usage/history", history_to_json(self.usage.history))

    def _clear_usage(self) -> None:
        self.usage.history.clear()
        self._save_usage()
        self._show_usage()

    def _show_usage(self) -> None:
        if self.usage.running:
            what = ("Camera + mic" if self.usage.camera and self.usage.mic
                    else "Camera" if self.usage.camera else "Mic" if self.usage.mic else "In use")
            text = f"{what} {format_duration(self.usage.elapsed())}"
        else:
            text = "Not in use"
        self.usage_label.setText(text)
        if self.settings_panel.isVisible():
            self.settings_panel.set_usage(text, self.usage.history)

    def _reset_stats(self) -> None:
        self.fps_label.setText("-- fps")
        self.mbps_label.setText("-- Mbit/s")
        self.decode_label.setText("")
        self.battery_label.setText("Battery --")
        if hasattr(self, "phone_battery_label"):
            self.phone_battery_label.hide()
        self.temp_label.setText("-- C")
        self.vcam_label.setText("Virtual camera: --")
        self.audio_label.setText("Mic: --")

    # -- connection -------------------------------------------------------

    def connect_to(self, address: str, code: str) -> None:
        """Fill in address and code and connect to the phone, as if typed and Connect clicked."""
        self.source_seg.setCurrentIndex(self.source_seg.findData("phone"))
        self.address_edit.setText(address)
        self.code_edit.setText(code)
        self._connect()

    def source_mode(self) -> str:
        return self.source_seg.currentData()

    def _on_source_mode(self, index: int) -> None:
        self.source_pages.setCurrentIndex(index)
        self._settings.setValue("source/mode", self.source_mode())
        if self._connected:
            self._disconnect()  # one source at a time
        self.message_label.clear()
        self._label_buttons()

    def _label_buttons(self) -> None:
        phone = self.source_mode() == "phone"
        self.connect_button.setText("Connect" if phone else "Start")
        self.disconnect_button.setText("Disconnect" if phone else "Stop")

    def _refresh_webcams(self) -> None:
        current = self.webcam_combo.currentText() or self._settings.value("source/webcam", "", type=str)
        self.webcam_combo.clear()
        names = list_webcams()
        self.webcam_combo.addItems(names)
        if current in names:
            self.webcam_combo.setCurrentText(current)
        self.webcam_combo.setPlaceholderText("No camera found" if not names else "")

    def _choose_image(self) -> None:
        start = str(Path(self._settings.value("source/image", "", type=str)).parent)
        path, _ = QFileDialog.getOpenFileName(self, "Choose an image or video", start, IMAGE_FILTER)
        if path:
            self.set_image(path)

    def set_image(self, path: str) -> None:
        """Use `path` as the image source (and restart it if the image source is running)."""
        self._settings.setValue("source/image", path)
        self._show_image_name()
        if self._connected and self.source_mode() == "image":
            self._connect()

    def _show_image_name(self) -> None:
        path = self._settings.value("source/image", "", type=str)
        self.image_label.setText(Path(path).name if path else "Nothing chosen")

    def set_vcam_enabled(self, on: bool) -> None:
        """The virtual camera switch: off closes the EyeX1 camera (the preview keeps running)."""
        self._pipeline.set_vcam_enabled(on)
        self._settings.setValue("vcam/enabled", bool(on))
        self.vcam_button.setText("Stop virtual camera" if on else "Start virtual camera")
        set_props(self.vcam_button, role="" if on else "primary")
        if not on:
            self.vcam_label.setText("Virtual camera: off")
            self._update_usage(False, self.usage.mic)

    def _connect(self) -> None:
        mode = self.source_mode()
        if mode == "webcam":
            device = self.webcam_combo.currentText()
            if not device:
                self._on_message("No camera on this PC was found (press Refresh list).")
                return
            self._settings.setValue("source/webcam", device)
            self._start_local(WebcamSource(device))
            return
        if mode == "image":
            path = self._settings.value("source/image", "", type=str)
            if not path:
                self._on_message("Choose an image or video first.")
                return
            self._start_local(media_source(path))
            return
        addr = parse_address(self.address_edit.text())
        code = self.code_edit.text().strip()
        if addr is None:
            self._on_message("Enter the phone's IP address (and optionally :port).")
            return
        if len(code) != 4:
            self._on_message("Enter the 4-digit code shown on the phone.")
            return
        host, port = addr
        self._settings.setValue("host", self.address_edit.text().strip())
        self._settings.setValue("code", code)
        self.message_label.clear()
        self._connected = True
        self._update_buttons()
        log.info("connecting to %s:%d", host, port)
        self._pipeline.connect(host, port, code)

    def _start_local(self, source) -> None:
        self.message_label.clear()
        self.controls.set_hello(None)  # the phone's controls do not apply
        self._connected = True
        self._update_buttons()
        self.state_label.setText(f"Starting {source.name}...")
        log.info("starting source %s", source.name)
        self._pipeline.start_source(source)

    def _disconnect(self) -> None:
        self._connected = False
        self._pipeline.disconnect()
        self._update_buttons()
        self._stop_usage()

    def _update_buttons(self) -> None:
        self.connect_button.setEnabled(not self._connected)
        self.disconnect_button.setEnabled(self._connected)

    def _send_control(self, cmd: dict) -> None:
        if not self._pipeline.send_control(cmd):
            log.info("control not sent (not streaming): %s", cmd)

    # -- slots (GUI thread) -------------------------------------------------

    def _on_preview(self) -> None:
        img = self._bridge.take_preview()
        if img is not None and self._connected:
            self.preview.set_frame(img)

    def _on_stats(self, s: dict) -> None:
        if not self._connected:
            return  # queued before Disconnect; would show stale data
        self.fps_label.setText(f"{s.get('fps', 0):.1f} fps")
        self.mbps_label.setText(f"{s.get('mbps', 0):.1f} Mbit/s")
        if "source" in s:
            self.mbps_label.setText("")
            self.decode_label.setText(s["source"] + (" · GPU" if s.get("gpu") else ""))
        else:
            self.decode_label.setText(("HW decode" if s.get("hw") else "SW decode") + (" · GPU" if s.get("gpu") else ""))
        if "battery" in s:
            self.battery_label.setText(f"Battery {s['battery']}%" + (" (charging)" if s.get("charging") else ""))
            self._show_phone_battery(int(s["battery"]), bool(s.get("charging")))
        if "temp_c" in s:
            self.temp_label.setText(f"{float(s['temp_c']):.1f} C")
        if "phone_audio" in s:
            self.controls.set_phone_audio(bool(s["phone_audio"]))
        if s.get("phone_video") is False:
            self.preview.clear()  # mic only: no stale last frame
        self.vcam_label.setText(f"Virtual camera: {s.get('vcam', '--')}")
        self.audio_label.setText(f"Mic: {s.get('audio', '--')}")
        self._update_usage(bool(s.get("camera_active")), bool(s.get("mic_active")))

    def _show_phone_battery(self, pct: int, charging: bool) -> None:
        """'Phone battery 85% · charging' in the Source card; red at LOW_BATTERY % or less when not charging."""
        low = pct <= LOW_BATTERY and not charging
        text = f"Phone battery {pct}%" + (" · charging" if charging else " · low" if low else "")
        set_props(self.phone_battery_label, role="error" if low else "")
        self.phone_battery_label.setText(text)
        self.phone_battery_label.show()

    def _on_message(self, text: str, error: bool = True) -> None:
        """Status message under Connect: problems in the danger colour, information in text-2."""
        set_props(self.message_label, role="error" if error else "secondary")
        self.message_label.setText(text)

    def _on_hello(self, hello: dict) -> None:
        if not self._connected:
            return  # queued before Disconnect; would show stale data
        self.controls.set_hello(hello)

    def _on_config(self, cfg: dict) -> None:
        if not self._connected:
            return  # queued before Disconnect; would show stale data
        self.controls.set_config(cfg)

    def _on_state(self, state: str) -> None:
        log.info("connection state: %s", state)
        if not (state == "stopped" and self._last_state in _GAVE_UP):
            self.state_label.setText(STATE_TEXT.get(state, state))
        self._last_state = state
        if state in _GAVE_UP:
            self._disconnect()  # the source gave up; free the worker threads and devices
        if state in ("stopped", *_GAVE_UP):
            self.controls.set_hello(None)
            self.preview.clear()
            self._reset_stats()
            self._stop_usage()

    def _on_phones(self, phones: list[FoundPhone]) -> None:
        self.phone_list.clear()
        for phone in phones:
            item = QListWidgetItem(f"{phone.name}\n{phone.host}:{phone.port}")
            item.setData(Qt.ItemDataRole.UserRole, f"{phone.host}:{phone.port}")
            self.phone_list.addItem(item)

    def _on_phone_clicked(self, item: QListWidgetItem) -> None:
        self.address_edit.setText(item.data(Qt.ItemDataRole.UserRole))

    def _on_preview_clicked(self, x: float, y: float) -> None:
        if not self.controls.focus_point_enabled():
            return
        # The preview shows the output, so invert what was really applied (incl. the phone's rotation).
        point = self._pipeline.canvas_to_picture(x, y)  # undo the letterbox bars first
        if point is None:
            return  # a click on a bar
        x, y = point
        size = self._pipeline.output_size
        if size is not None:  # then Zoom & Pan, then the rotation and mirroring
            x, y = unzoom(x, y, self._pipeline.zoom_crop(*size), *size)
        sx, sy = preview_to_stream(x, y, *self._pipeline.effective_transform())
        self._send_control({"cmd": "focus_point", "x": round(sx, 4), "y": round(sy, 4)})

    def _save_transform(self, mirror: bool, flip: bool, rotate: int) -> None:
        """The phone streams in sensor orientation: remember the user's rotation/mirroring."""
        self._settings.setValue("output/mirror", mirror)
        self._settings.setValue("output/flip", flip)
        self._settings.setValue("output/rotate", rotate)

    # -- LUT ------------------------------------------------------------

    # -- looks ----------------------------------------------------------

    def select_look(self, key: str) -> None:
        """Use the built-in look `key` ("" = none). Its colour joins the output's colour table and
        its optical effects (glow, grain, ...) join the Effects card's: both prepared on worker threads."""
        look = LOOKS_BY_KEY.get(key)
        self._settings.setValue("look/key", key if look else "")
        if look is not None and self.controls.look_strength_pct() > 0:
            self.controls.set_look(key, status=f"Preparing {look.name}...")
        else:
            self.controls.set_look(key if look else "")
        self._update_colour()
        self._update_film()

    # -- film, detail and frame effects (the look's + the Effects card's, per frame) ------------

    def _update_film(self) -> None:
        """Build the per-frame effects processor (look + sliders) on a worker thread and warm its
        grain/vignette textures for the current frame size, so swapping it in never stalls the
        video. One at a time; changes meanwhile are folded into one follow-up."""
        if self._restoring:
            return
        adj = self.controls.effects()
        z = (adj.fx_zoom, adj.fx_pan_x, adj.fx_pan_y)
        self._pipeline.set_zoom(*z)  # instant: no preparation needed
        look = LOOKS_BY_KEY.get(self.controls.look_key())
        strength = self.controls.look_strength_pct() / 100
        target = (look.key if look else None, strength, adj)
        if target == self._film_target and not self._film_pending:
            return
        self._film_request += 1
        if self._film_busy:
            self._film_pending = True
            return
        self._film_busy, self._film_target = True, target
        request, size = self._film_request, self._pipeline.output_size

        def work() -> None:
            try:
                proc = film_processor(look, strength, adj)
                if proc is not None and size is not None:
                    proc.warm(*size)
            except Exception:
                log.exception("effects processor failed")
                proc = None
            try:
                self._bridge.film_ready.emit(request, proc)
            except RuntimeError:  # the window closed meanwhile
                pass

        threading.Thread(target=work, name="eyex1-film", daemon=True).start()

    def _on_film_ready(self, request: int, proc) -> None:
        self._film_busy = False
        if request == self._film_request:
            self._pipeline.set_look(proc)
        if self._film_pending:
            self._film_pending = False
            self._film_target = None
            self._update_film()

    # -- colour (LUT + look colour + effects colour, one table) ----------------

    def _colour_state(self) -> ColourState:
        look = LOOKS_BY_KEY.get(self.controls.look_key())
        return ColourState(cube=self._cube, cube_id=f"{self._cube_loads}:{self._cube_name}",
                           lut_strength=self.controls.lut_strength_pct() / 100,
                           look=look, look_strength=self.controls.look_strength_pct() / 100,
                           adj=self.controls.effects().colour_part())

    def _update_colour(self) -> None:
        """Re-bake the output's colour table from the current LUT, look and effects (~0.1-0.4 s on a
        worker thread). One bake at a time; changes made meanwhile are folded into one follow-up
        bake, so dragging a slider never queues stale work. The old colours stay until it is ready."""
        if self._restoring:
            return
        state = self._colour_state()
        if state == self._colour_target and not self._colour_pending:
            return  # e.g. only a film/frame slider moved: the colours are already right
        self._colour_request += 1
        self._colour_target = state
        if state.is_identity:
            self._colour_pending = False
            self._pipeline.set_colour(None)
            self.controls.set_look(self.controls.look_key())
            return
        if self._colour_busy:
            self._colour_pending = True
            return
        self._colour_busy = True
        request = self._colour_request

        def work() -> None:
            try:
                tables, failed = self._colour_baker.bake(state), False
            except Exception:
                log.exception("colour bake failed")
                tables, failed = None, True
            try:
                self._bridge.colour_ready.emit(request, tables, failed)
            except RuntimeError:  # the window closed while baking
                pass

        threading.Thread(target=work, name="eyex1-colour", daemon=True).start()

    def _on_colour_ready(self, request: int, tables, failed: bool) -> None:
        self._colour_busy = False
        if request == self._colour_request:
            self._pipeline.set_colour(tables)
            self.controls.set_look(self.controls.look_key())  # clears "Preparing ..."
            if failed:
                self._on_message("The colours could not be prepared (see the log).")
        if self._colour_pending:
            self._colour_pending = False
            self._colour_target = None
            self._update_colour()

    # -- effects ----------------------------------------------------------

    def apply_effects(self, adj: Adjustments) -> None:
        """Save the slider values; colour sliders go into the colour table, the others into the
        per-frame effects (only what changed is prepared again)."""
        for sl in SLIDERS:
            self._settings.setValue(f"effects/{sl.key}", getattr(adj, sl.key))
        self._settings.setValue("effects/preset", self.controls.current_preset())
        self._update_preset_marker()
        self._update_colour()
        self._update_film()

    # -- presets ----------------------------------------------------------

    def _ask_text(self, title: str, label: str, text: str = "") -> str | None:
        value, ok = QInputDialog.getText(self, title, label, text=text)
        return value if ok else None

    def _ask_yes(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def _ask_open_path(self) -> str:
        path, _ = QFileDialog.getOpenFileName(self, "Import preset", "", "EyeX1 presets (*.json);;All files (*)")
        return path

    def _ask_save_path(self, name: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, "Export preset", f"{name}.json", "EyeX1 presets (*.json)")
        return path

    def _refresh_presets(self, current: str) -> None:
        """Refill the preset list, select `current` and show whether the sliders still match it."""
        self.controls.set_presets(self.presets.all(), current)
        self._settings.setValue("effects/preset", self.controls.current_preset())
        self._update_preset_marker()

    def _update_preset_marker(self) -> None:
        name = self.controls.current_preset()
        preset = self.presets.get(name) if name else None
        eff = self.controls.effects()
        self.controls.set_preset_modified(preset is not None and eff != apply_preset(preset, eff))

    def _activate_preset(self, name: str) -> None:
        """Put a preset's values on the sliders (zoom and pan stay) and make it the current one."""
        self._refresh_presets(name)
        self.controls.set_effects(apply_preset(self.presets.get(name), self.controls.effects()))
        self.apply_effects(self.controls.effects())

    def _on_preset_selected(self, name: str) -> None:
        self.presets.refresh()  # the files may have changed outside the app
        preset = self.presets.get(name) if name else None
        if name and preset is None:
            self._refresh_presets("")  # the sliders keep their values
            QMessageBox.warning(self, "Preset", f'The preset "{name}" no longer exists.')
            return
        self.controls.set_effects(apply_preset(preset, self.controls.effects()))
        self.apply_effects(self.controls.effects())

    def _ask_preset_name(self, title: str, text: str = "", *, same_ok: str | None = None) -> str | None:
        """Ask for a valid new preset name, asking again after an error. None = cancelled.
        `same_ok`: a name the answer may equal (case-insensitively), as when renaming."""
        while True:
            answer = self._ask_text(title, "Preset name:", text)
            if answer is None:
                return None
            name = answer.strip()
            if same_ok is not None and name.casefold() == same_ok.casefold() and name:
                return name
            if (err := check_name(self.presets, name)) is None:
                return name
            QMessageBox.warning(self, title, err)
            text = name

    def _on_preset_save_as(self) -> None:
        title = "Save preset"
        text = ""
        while True:
            answer = self._ask_text(title, "Preset name:", text)
            if answer is None:
                return
            name = answer.strip()
            existing = next((p for p in self.presets.user() if p.name.strip().casefold() == name.casefold()), None)
            if existing is not None:
                if not self._ask_yes(title, f'A preset named "{existing.name}" exists. Replace it?'):
                    return
                name = existing.name
                break
            if (err := check_name(self.presets, name)) is None:
                break
            QMessageBox.warning(self, title, err)
            text = name
        try:
            self.presets.save(from_adjustments(name, self.controls.effects()))
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, title, str(e))
            return
        self._refresh_presets(name)

    def _current_user_preset(self) -> Preset | None:
        p = self.presets.get(self.controls.current_preset())
        return p if p is not None and not p.builtin else None

    def _on_preset_save(self) -> None:
        p = self._current_user_preset()
        if p is None:
            return
        try:
            self.presets.save(from_adjustments(p.name, self.controls.effects()))
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, "Save preset", str(e))
            return
        self._update_preset_marker()

    def _on_preset_rename(self) -> None:
        p = self._current_user_preset()
        if p is None:
            return
        new = self._ask_preset_name("Rename preset", p.name, same_ok=p.name)
        if new is None or new == p.name:
            return
        try:
            self.presets.rename(p.name, new)
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, "Rename preset", str(e))
            return
        self._refresh_presets(new)

    def _on_preset_delete(self) -> None:
        p = self._current_user_preset()
        if p is None or not self._ask_yes("Delete preset", f'Delete the preset "{p.name}"?'):
            return
        try:
            self.presets.delete(p.name)
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, "Delete preset", str(e))
            return
        self._refresh_presets("")  # the sliders keep their values

    def _on_preset_export(self) -> None:
        name = self.controls.current_preset()
        if not name:
            return
        path = self._ask_save_path(safe_stem(name))
        if not path:
            return
        try:
            self.presets.export_file(name, Path(path))
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, "Export preset", str(e))

    def _on_preset_import(self) -> None:
        path = self._ask_open_path()
        if not path:
            return
        try:
            imported = self.presets.import_file(Path(path))
        except (PresetError, OSError) as e:
            QMessageBox.warning(self, "Import preset", str(e))
            return
        self._activate_preset(imported.name)

    def _on_look_strength(self, pct: int) -> None:
        self._settings.setValue("look/strength", pct)
        self.select_look(self.controls.look_key())

    def _choose_lut(self) -> None:
        start = str(Path(self._settings.value("output/lut_path", "", type=str)).parent)
        path, _ = QFileDialog.getOpenFileName(self, "Load LUT", start, "Cube LUTs (*.cube);;All files (*)")
        if path:
            self.load_lut(path)

    def load_lut(self, path: str) -> bool:
        """Load and apply a .cube LUT. On failure the LUT is cleared and the message says why."""
        try:
            cube = load_cube(path)
        except CubeError as e:
            self._clear_lut()
            self._on_message(f"LUT not loaded: {e}")
            return False
        self._cube, self._cube_name = cube, Path(path).name
        self._cube_loads += 1
        self._settings.setValue("output/lut_path", str(path))
        self.controls.set_lut_name(self._cube_name)
        self._apply_lut()
        self._on_message(f"LUT loaded: {self._cube_name}", error=False)
        return True

    def _clear_lut(self) -> None:
        if self.message_label.text().startswith("LUT loaded"):
            self.message_label.clear()  # no longer true
        self._cube, self._cube_name = None, ""
        self._settings.remove("output/lut_path")
        self.controls.set_lut_name(None)
        self._update_colour()

    def _on_lut_strength(self, pct: int) -> None:
        self._settings.setValue("output/lut_strength", pct)
        self._apply_lut()

    def _apply_lut(self) -> None:
        self._update_colour()  # 0 % (or no LUT) leaves it out of the colour table

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not getattr(self, "_fitted_on_show", False):  # the stylesheet's padding is known only now
            self._fitted_on_show = True
            self._fit_controls()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._browser.stop()
        self._disconnect()
        self._settings.sync()
        super().closeEvent(event)
