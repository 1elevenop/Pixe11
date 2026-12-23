"""Pixe11 desktop window: logo, source (phone / webcam / image) and the virtual camera switch
(left), the signal path over the preview (centre, see signal_path.py), camera controls (right,
see controls.py) and a status bar, on a dot-grid backdrop.

Pipeline and discovery callbacks arrive on worker threads; `_Bridge` re-emits them as Qt
signals so every widget update happens on the GUI thread.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import (QCoreApplication, QEasingCurve, QObject, QPoint, QPointF, QRectF, QSettings, Qt, QTimer,
                            QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetricsF,
    QPen,
    QIcon,
    QImage,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QRegularExpressionValidator,
    QShortcut,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .capture import Recorder, RecordingResult, default_photos_dir, default_videos_dir, save_photo
from .capture_bar import CaptureBar
from .controls import VOICE_STRENGTH, ControlPanel
from .discovery import FoundPhone, PhoneBrowser
from .colour import ColourBaker, ColourState
from .pair_flow import PairFlow, Target
from .pair_panel import PairPanel
from .effects import SLIDERS, Adjustments, film_processor
from .looks import LOOKS_BY_KEY
from .lut import CubeError, CubeLut, load_cube
from . import appdata, audio, depth, gpu, installer, overlay, tether, updates, usb
from .pipeline import ASPECTS, AUDIO_DEVICE, Pipeline, preview_to_stream, unzoom
from .presets import Preset, PresetError, PresetStore, apply as apply_preset, check_name, from_adjustments, safe_stem
from .sources import ImageSource, WebcamSource, list_webcams
from . import theme
from . import ascii_fx
from .settings_panel import SettingsPanel
from .signal_path import SignalPath
from .update_bar import UpdateBar
from .theme import ASSETS_DIR, glow, mono, qcolor, set_props
from .usage import UsageTimer, format_duration, history_from_json, history_to_json
from .vcam import apps_hint
from .version import __version__
from .widgets import Card, Segmented

log = logging.getLogger("phonecam.ui")
LOW_BATTERY = 20  # % at or below which the phone battery line turns red (when not charging)

APP_NAME = "Pixe11"
DEFAULT_PORT = 4747
SOURCES = [("phone", "Phone"), ("webcam", "Webcam"), ("image", "Media")]
IMAGE_FILTER = ("Pictures and videos (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.mov *.m4v *.mkv *.webm *.avi);;"
                "All files (*)")
STATE_TEXT = {
    "connecting": "Connecting...",
    "streaming": "Streaming",
    "reconnecting": "Connection lost - reconnecting...",
    "auth_failed": "Wrong code - check the code shown on the phone",
    "rate_limited": "Too many wrong codes - pairing is locked on the phone for now",
    "not_paired": "Not paired yet",
    "update_needed": "Update Pixe11 on the phone",
    "stopped": "Disconnected",
    "source_failed": "Stopped",
}

# connection state -> status tone (theme dots and the signal path): blue light only while live
STATE_TONE = {"streaming": "live", "connecting": "wait", "reconnecting": "wait", "auth_failed": "error",
              "rate_limited": "error", "not_paired": "error", "update_needed": "error",
              "source_failed": "error", "stopped": "idle"}

_AUTH_FAILURES = ("auth_failed", "rate_limited", "not_paired", "update_needed")
_GAVE_UP = (*_AUTH_FAILURES, "source_failed")  # the source ended by itself: free everything



def mic_hint(cable: bool, mic: str | None) -> str:
    """Card 02's line telling the user which microphone to pick in their call app."""
    if not cable:
        return audio.VBCABLE_MISSING
    name = f"\"{mic}\"" if mic else "the VB-Cable recording device"
    return (f"Phone mic: in Zoom, Teams or Discord choose the microphone {name}. "
            "A \"… Hands-Free\" mic is the phone's Bluetooth link, not Pixe11.")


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
    usb_phones = Signal(object)  # list[usb.UsbPhone] from the USB watcher
    adb_downloaded = Signal(str)  # error text: "" = done
    tethered = Signal(object)  # tether.TetherState from the USB tethering watcher
    metric_done = Signal(bool)  # "Keep internet on Wi-Fi": False = the UAC prompt was refused
    colour_ready = Signal(int, object, bool)  # (request number, NV12Tables or None, failed?)
    film_ready = Signal(int, object)  # (request number, looks.LookProcessor or None)
    update_checked = Signal(object, str, bool)  # (updates.Release or None, error text, asked by the user?)
    update_progress = Signal(int, int)  # one-click update download: (bytes so far, total)
    update_staged = Signal(object, str)  # (installer.Staged or None, error text: "" = ready to swap)
    photo_saved = Signal(str, str)  # (path, error text)
    recording_done = Signal(object)  # capture.RecordingResult or None
    depth_progress = Signal(int, int)  # the depth model download: (bytes so far, total)
    depth_downloaded = Signal(object, str)  # (the download's cancel event, error text: "" = done)
    depth_error = Signal(str)  # the depth model stopped (from the estimator thread)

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


class Backdrop(QWidget):
    """The window's ground: the theme background with a faint dot grid (theme.dot_grid)."""

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        theme.dot_grid(p, event.rect())
        p.end()


class PreviewWidget(QWidget):
    """Draws the latest RGB frame, aspect kept; a click emits normalized image coords. Where `can_drag`
    says so (an overlay layer under the pointer), a press starts a drag instead: `drag_started`, `dragged`
    (normalized coords as the pointer moves) and `drag_finished`."""

    clicked = Signal(float, float)
    drag_started = Signal(float, float)
    dragged = Signal(float, float)
    drag_finished = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._img: QImage | None = None
        self._buf: np.ndarray | None = None  # keeps the QImage's memory alive
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._mascot = QImage(str(ASSETS_DIR / "mascot-figure.png"))  # shown while there is no video
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._flash = 0.0  # white over the picture when a photo is taken, fading out
        self._flash_anim = QVariantAnimation(self)
        self._flash_anim.setDuration(theme.MOTION["enter"] + 120)
        self._flash_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._flash_anim.valueChanged.connect(self._set_flash)
        self.can_drag = None  # (x, y) -> bool, normalized coords
        self._dragging = False
        self.setMouseTracking(True)

    def flash(self) -> None:
        """The shutter: a quick white flash over the picture."""
        self._flash_anim.stop()
        self._flash_anim.setStartValue(0.75)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.start()

    def _set_flash(self, value) -> None:
        self._flash = float(value)
        self.update()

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

    EMPTY_ASCII = (
        "phone ··· wi-fi ··· pixe11 ··· camera",
        "connect a phone, pick a webcam or open a file",
    )

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = theme.RADIUS["card"]
        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(qcolor("border"), 1))
        p.setBrush(qcolor("well"))
        p.drawRoundedRect(frame, r, r)
        rect = self._image_rect()
        if rect is None:
            self._paint_empty(p)
        else:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(rect, self._img)
            if self._flash > 0:
                p.fillRect(rect, QColor(255, 255, 255, int(255 * self._flash)))
        self._paint_corners(p)
        p.end()

    def _paint_corners(self, p: QPainter) -> None:
        """Viewfinder marks in the four corners: a quiet technical frame around the picture."""
        p.setPen(QPen(qcolor("text_3"), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
        m, k = 14.0, 14.0
        w, h = self.width(), self.height()
        for x, y, dx, dy in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
            p.drawLine(QPointF(x, y), QPointF(x + dx * k, y))
            p.drawLine(QPointF(x, y), QPointF(x, y + dy * k))

    def _paint_empty(self, p: QPainter) -> None:
        """No video: the mascot, then a terminal-style NO SIGNAL block in mono."""
        lines = 3
        block = 22 + 18 * (lines - 1)
        top = (self.height() - block) / 2
        if not self._mascot.isNull() and self.height() >= 300:
            h = min(150, self.height() // 3)
            w = h * self._mascot.width() / self._mascot.height()
            top = (self.height() - h - 20 - block) / 2
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.setOpacity(0.8 if theme.current_mode() == "dark" else 0.9)
            mascot = self._mascot if theme.current_mode() == "dark" else self._mascot_ink()
            p.drawImage(QRectF((self.width() - w) / 2, top, w, h), mascot)
            p.setOpacity(1.0)
            top += h + 20
        head = theme.eyebrow_font(self.font(), 12)
        p.setFont(head)
        p.setPen(qcolor("text_2"))
        p.drawText(QRectF(0, top, self.width(), 22), Qt.AlignmentFlag.AlignCenter, "[ no signal ]")
        mono_font = QFont(theme.MONO)
        mono_font.setPixelSize(12)
        p.setFont(mono_font)
        p.setPen(qcolor("text_3"))
        fm = QFontMetricsF(mono_font)
        for k, line in enumerate(self.EMPTY_ASCII):
            text = fm.elidedText(line, Qt.TextElideMode.ElideRight, self.width() - 40)
            p.drawText(QRectF(0, top + 22 + 18 * k, self.width(), 18), Qt.AlignmentFlag.AlignCenter, text)

    def _mascot_ink(self) -> QImage:
        """The white-line mascot inverted to ink for the Light theme (cached)."""
        if getattr(self, "_ink", None) is None:
            ink = self._mascot.convertToFormat(QImage.Format.Format_ARGB32)
            ink.invertPixels(QImage.InvertMode.InvertRgb)
            self._ink = ink
        return self._ink

    def _norm(self, pos: QPointF) -> tuple[float, float] | None:
        rect = self._image_rect()
        if rect is None or not rect.contains(pos):
            return None
        return (pos.x() - rect.x()) / rect.width(), (pos.y() - rect.y()) / rect.height()

    def _draggable(self, point: tuple[float, float] | None) -> bool:
        return point is not None and self.can_drag is not None and bool(self.can_drag(*point))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        point = self._norm(event.position())
        if point is None or event.button() != Qt.MouseButton.LeftButton:
            return
        if self._draggable(point):
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.drag_started.emit(*point)
        else:
            self.clicked.emit(*point)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        rect = self._image_rect()
        if self._dragging and rect is not None:
            pos = event.position()
            self.dragged.emit((pos.x() - rect.x()) / rect.width(), (pos.y() - rect.y()) / rect.height())
            return
        over = self._draggable(self._norm(event.position()))
        self.setCursor(Qt.CursorShape.OpenHandCursor if over else Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.drag_finished.emit()


def default_presets_dir() -> Path:
    return appdata.data_dir() / "presets"


class MainWindow(QMainWindow):
    def __init__(self, pipeline: Pipeline | None = None, browser_factory=PhoneBrowser,
                 settings: QSettings | None = None, presets_dir: Path | None = None, usb_factory=None,
                 tether_factory=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "pixe11.ico")))
        self.resize(1500, 820)
        self._pipeline = pipeline if pipeline is not None else Pipeline()
        self._settings = settings if settings is not None else QSettings("PhoneCam", "PhoneCam")
        accent = self._settings.value("ui/accent", theme.DEFAULT_ACCENT, type=str)
        if theme.normalise_accent(accent) == theme.LEGACY_ACCENT:  # the old default red: now cobalt
            accent = theme.DEFAULT_ACCENT
            self._settings.setValue("ui/accent", accent)
        theme.restyle(self._settings.value("ui/theme", "dark", type=str), accent)
        self.usage = UsageTimer(history_from_json(self._settings.value("usage/history", "", type=str)))
        self.presets = PresetStore(presets_dir if presets_dir is not None else default_presets_dir())
        self.presets.refresh()
        self._connected = False
        self._last_state = "stopped"
        self._stats: dict = {}  # the last stats while connected (signal path)
        self._stream_cfg: dict = {}  # the phone's last CONFIG (signal path)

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
        self._bridge.depth_progress.connect(self._on_depth_progress)
        self._bridge.depth_downloaded.connect(self._on_depth_downloaded)
        self._bridge.depth_error.connect(self._on_depth_error)
        self._depth_est = None  # the running depth.DepthEstimator while Depth is on
        self._depth_cancel: threading.Event | None = None  # set to stop the running model download
        self._depth_can_ask = False  # at start-up a missing model turns Depth off without asking
        self._depth_was_on = False  # Depth was on at the last _update_depth: only a switch-on asks
        self._depth_closed = False  # the window has closed: nothing starts again
        self._depth_estimator = depth.DepthEstimator  # what runs the model (tests use a fake)
        self._depth_download = depth.download_model
        self._pipeline.on_preview = self._bridge.post_preview
        self._pipeline.on_stats = self._bridge.stats.emit
        self._pipeline.on_message = self._bridge.message.emit
        self._pipeline.on_hello = self._bridge.hello.emit
        self._pipeline.on_stream_config = self._bridge.config.emit
        self._pipeline.on_state = self._bridge.state.emit

        central = Backdrop()
        central.setObjectName("central")
        layout = QHBoxLayout(central)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(20)
        layout.addWidget(self._build_left())
        centre = QVBoxLayout()
        centre.setSpacing(14)
        self.update_bar = UpdateBar()
        self.update_bar.skip.connect(lambda version: self._settings.setValue("updates/skipped", version))
        self.update_bar.set_one_click(installer.can_update_in_place())
        self.update_bar.install.connect(self._install_update)
        self.update_bar.cancel.connect(lambda: self._update_cancel.set())
        self._update_cancel = threading.Event()
        centre.addWidget(self._build_update_notice())
        centre.addWidget(self.update_bar)
        self.signal_path = SignalPath()
        centre.addWidget(self.signal_path)
        self.preview = PreviewWidget()
        self.preview.clicked.connect(self._on_preview_clicked)
        centre.addWidget(self.preview, 1)
        self.pair_panel = PairPanel(self.preview)
        over = QVBoxLayout(self.preview)  # the panel covers the whole preview
        over.setContentsMargins(0, 0, 0, 0)
        over.addWidget(self.pair_panel)
        self.pair_flow = PairFlow(self.pair_panel, self._settings, self)
        self.pair_flow.changed.connect(self._update_buttons)
        self.pair_flow.paired.connect(self._on_paired)
        self._target: Target | None = None  # the phone of the last Connect
        self.capture_bar = CaptureBar()
        self.capture_bar.photo_clicked.connect(self.take_photo)
        self.capture_bar.record_clicked.connect(self.toggle_recording)
        self.capture_bar.open_folder.connect(self._open_last_capture)
        centre.addWidget(self.capture_bar)
        self._recorder = Recorder()
        self._last_capture: Path | None = None
        self._saving_video = False
        self._rec_tick = QTimer(self)
        self._rec_tick.setInterval(500)
        self._rec_tick.timeout.connect(self._show_recording)
        QShortcut(QKeySequence("F9"), self, activated=self.take_photo)
        QShortcut(QKeySequence("F10"), self, activated=self.toggle_recording)
        self._bridge.photo_saved.connect(self._on_photo_saved)
        self._bridge.recording_done.connect(self._on_recording_done)
        layout.addLayout(centre, 1)
        self.controls = ControlPanel()
        self.controls.command.connect(self._send_control)
        # Phone microphone: off unless the user turned it on before; it needs VB-Cable
        self.controls.cable_check = lambda: audio.cable_present(AUDIO_DEVICE)
        self.controls.mic_check.blockSignals(True)
        self.controls.mic_check.setChecked(self._settings.value("audio/phone_mic", False, type=bool))
        self.controls.mic_check.blockSignals(False)
        self.controls.set_voice(str(self._settings.value("audio/voice", "off")),
                                self._settings.value("audio/voice_strength", VOICE_STRENGTH, type=int))
        self.controls.voice_changed.connect(self._on_voice_changed)
        self._apply_voice()
        self.controls.phone_mic_changed.connect(lambda on: self._settings.setValue("audio/phone_mic", on))
        self.controls.cable_missing.connect(self._show_cable_howto)
        # Overlays (card 07): blended after every effect; the list is remembered
        self._overlays = overlay.OverlayStack()
        self._overlay_drag: tuple | None = None  # (layer index, start x, start y, start dx, start dy)
        self._pipeline.set_overlays(self._overlays)
        try:
            stored = json.loads(self._settings.value("overlays/layers", "[]", type=str) or "[]")
        except ValueError:
            stored = []
        self.controls.overlays.set_layers(overlay.layers_from_json(stored))
        self.controls.overlays.changed.connect(self._on_overlays_changed)
        # Focus peaking: while the user moves the Focus slider (and 1.5 s after), the preview tints what is sharp
        self._peaking_off = QTimer(self)
        self._peaking_off.setSingleShot(True)
        self._peaking_off.setInterval(1500)
        self._peaking_off.timeout.connect(lambda: self._pipeline.set_peaking(None))
        self.controls.focus.slider.actionTriggered.connect(self._on_focus_moved)
        self.controls.focus.slider.sliderReleased.connect(self._on_focus_moved)
        self._on_overlays_changed(self.controls.overlays.layers(), save=False)
        self.preview.can_drag = lambda x, y: self._connected and self._overlays.layer_at(x, y) is not None
        self.preview.drag_started.connect(self._on_overlay_drag_started)
        self.preview.dragged.connect(self._on_overlay_dragged)
        self.preview.drag_finished.connect(self._on_overlay_drag_finished)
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
        self.set_aspect(self._settings.value("output/aspect", 0.0, type=float))
        self.aspect_combo.currentIndexChanged.connect(lambda _i: self.set_aspect(self.aspect_combo.currentData()))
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
        self.controls.ascii_section.set_text(self._settings.value("effects/ascii_text", "", type=str))
        self.controls.set_advanced(self._settings.value("effects/advanced", False, type=bool))
        self.controls.advanced_toggled.connect(lambda on: self._settings.setValue("effects/advanced", on))
        remembered =self._settings.value("effects/preset", "", type=str)
        self._refresh_presets(remembered if self.presets.get(remembered) is not None else "")
        self._restoring = False
        self._fit_controls()
        self._update_colour()  # one bake for the restored LUT, look and effects together
        self._update_film()
        self._update_ascii()
        self._depth_can_ask = True  # from now on only the user turns Depth on
        self._refresh_path()

        self._browser = browser_factory(self._bridge.phones.emit)
        self._browser.start()
        self._bridge.usb_phones.connect(self._on_usb_phones)
        self._bridge.adb_downloaded.connect(self._on_adb_downloaded)
        self._usb = (usb_factory or usb.UsbWatcher)(self._bridge.usb_phones.emit)
        self._usb.start()
        self._bridge.tethered.connect(self._on_tethered)
        self._bridge.metric_done.connect(self._on_metric_done)
        self._tether = (tether_factory or tether.TetherWatcher)(self._bridge.tethered.emit)
        self._tether.start()
        self._sync_usb()

        self._bridge.update_checked.connect(self._on_update_checked)
        self._bridge.update_progress.connect(self._on_update_progress)
        self._bridge.update_staged.connect(self._on_update_staged)
        self._update_status = ""
        if installer.app_dir() is not None:
            self._report_last_update(installer.take_result())
        self._show_saved_release()
        self._update_timer = QTimer(self)  # hourly; check_updates itself asks GitHub at most every 6 h
        self._update_timer.setInterval(3600 * 1000)
        self._update_timer.timeout.connect(self.check_updates)
        self._update_timer.start()
        QTimer.singleShot(3000, self.check_updates)  # after start-up, not during it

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
        cards = [card for card in self.cards() if self.controls.isAncestorOf(card)]
        for card in cards:  # closed ones too: opened later, they were cut off at the right edge
            card.frame.show()
        with self.controls.all_effect_rows_shown():  # as wide as the Advanced effects need, even while hidden
            width = self.controls.sizeHint().width()
        for card in cards:
            card.frame.setVisible(card.is_expanded())
        scroll.setFixedWidth(width + scroll.verticalScrollBar().sizeHint().width() + 2 * scroll.frameWidth())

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
        """Editorial masthead: the logo, a large wordmark and a tracked mono strapline."""
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 0, 4)
        row.setSpacing(12)
        self.logo_label = QLabel()
        logo = QPixmap(str(ASSETS_DIR / "pixe11-icon.png")).scaledToHeight(96, Qt.TransformationMode.SmoothTransformation)
        logo.setDevicePixelRatio(2.0)  # 48 px tall, sharp on HiDPI screens
        self.logo_label.setPixmap(logo)
        row.addWidget(self.logo_label)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(set_props(QLabel(APP_NAME), role="display"))
        words.addWidget(set_props(QLabel("Phone → PC camera"), role="eyebrow"))
        row.addLayout(words)
        row.addStretch(1)
        return row

    def _build_update_notice(self) -> QFrame:
        """What the last one-click update did, above the update bar until ✕ or "Check now"."""
        self.update_notice = set_props(QFrame(), role="card")
        lay = QHBoxLayout(self.update_notice)
        lay.setContentsMargins(16, 10, 10, 10)
        lay.setSpacing(10)
        self.update_notice_label = QLabel()
        self.update_notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.update_notice_label.setWordWrap(True)
        lay.addWidget(self.update_notice_label, 1)
        self.update_notice_close = set_props(QPushButton("✕"), role="icon")
        self.update_notice_close.setFixedSize(28, 26)
        self.update_notice_close.setAccessibleName("Close this message")
        self.update_notice_close.clicked.connect(self.update_notice.hide)
        lay.addWidget(self.update_notice_close, 0, Qt.AlignmentFlag.AlignTop)
        self.update_notice.hide()
        return self.update_notice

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
        self.connect_button = glow(set_props(QPushButton(), role="primary"), radius=16, strength=90)
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button = QPushButton()
        self.disconnect_button.clicked.connect(self._disconnect)
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.disconnect_button)
        lay.addLayout(buttons)
        self.state_dot = set_props(QLabel(), role="dot", tone="idle")
        self.state_label = set_props(QLabel(STATE_TEXT["stopped"]), role="state")
        self.state_label.setWordWrap(True)
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)  # it names the source
        self.message_label = set_props(QLabel(), role="error")
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)  # errors and server replies
        self.phone_battery_label = mono(QLabel())  # the connected phone's battery, under the state
        self.phone_battery_label.hide()
        self.phone_battery_label.setWordWrap(True)
        state_row = QHBoxLayout()
        state_row.setSpacing(8)
        state_row.addWidget(self.state_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        state_row.addWidget(self.state_label, 1)
        lay.addLayout(state_row)
        lay.addWidget(self.phone_battery_label)
        lay.addWidget(self.message_label)
        self._label_buttons()
        return box

    def _build_phone_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        found_row = QHBoxLayout()
        found_row.addWidget(set_props(QLabel("Phones found"), role="secondary"), 1)
        self.usb_button = QPushButton("USB cable…")
        self.usb_button.setToolTip("Connect the phone over a USB cable instead of Wi-Fi")
        self.usb_button.clicked.connect(self._show_usb_help)
        found_row.addWidget(self.usb_button)
        lay.addLayout(found_row)
        self.phone_list = mono(QListWidget())
        self.phone_list.setMinimumHeight(72)  # room for two phones; short, so card 02 fits without scrolling
        self.phone_list.setMaximumHeight(120)
        self.phone_list.itemClicked.connect(self._on_phone_clicked)
        self.phone_list.itemDoubleClicked.connect(lambda item: (self._on_phone_clicked(item), self._connect()))
        lay.addWidget(self.phone_list, 1)
        self.usb_hint = set_props(QLabel(), role="secondary")
        self.usb_hint.setWordWrap(True)
        self.usb_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.usb_hint.hide()
        lay.addWidget(self.usb_hint)
        self.internet_hint = set_props(QLabel(
            "Windows now sends this PC's internet through the phone. That may use mobile data."), role="secondary")
        self.internet_hint.setWordWrap(True)
        self.internet_hint.hide()
        lay.addWidget(self.internet_hint)
        self.internet_button = QPushButton("Keep internet on Wi-Fi")
        self.internet_button.setToolTip("Windows uses the phone's connection last. The video stays on the cable.\n"
                                        "Windows asks for permission once.")
        self.internet_button.clicked.connect(self._keep_internet)
        self.internet_button.hide()
        lay.addWidget(self.internet_button)
        form = QFormLayout()
        self.address_edit = mono(QLineEdit(self._settings.value("host", "", type=str)))
        self.address_edit.setPlaceholderText(f"IP or IP:port (port {DEFAULT_PORT}), or pick a phone above")
        self.code_edit = mono(QLineEdit(self._settings.value("code", "", type=str)))
        self.code_edit.setPlaceholderText("4-digit code")
        self.code_edit.setMaxLength(4)
        self.code_edit.setValidator(QRegularExpressionValidator(r"\d{0,4}", self.code_edit))
        self.code_edit.returnPressed.connect(self._connect)
        form.addRow("Address", self.address_edit)
        form.addRow("Code", self.code_edit)
        self._phone_form = form
        form.setRowVisible(self.code_edit, self.allow_old())  # only the old protocol has a code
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
        hint = set_props(QLabel("A picture, GIF or video as the camera (GIFs and videos loop, without sound; no phone needed)"), role="secondary")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.image_label = mono(QLabel())
        self.image_label.setWordWrap(True)
        self.image_label.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.image_label)
        choose = QPushButton("Choose file...")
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
        self.mic_hint.setTextFormat(Qt.TextFormat.PlainText)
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
        self.aspect_combo = QComboBox()
        self.aspect_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for label, ratio in ASPECTS:
            self.aspect_combo.addItem(label, ratio)
        self.aspect_combo.setToolTip("Frame the picture to this shape with black bars (the camera keeps its size)")
        form.addRow("Aspect", self.aspect_combo)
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

    def set_aspect(self, ratio: float) -> None:
        """The output's picture shape (pipeline.ASPECTS; 0 = full frame); remembered."""
        i = next((k for k, (_l, r) in enumerate(ASPECTS) if abs(r - (ratio or 0)) < 0.01), 0)
        self.aspect_combo.blockSignals(True)
        self.aspect_combo.setCurrentIndex(i)
        self.aspect_combo.blockSignals(False)
        self._pipeline.set_aspect(ASPECTS[i][1] or None)
        self._settings.setValue("output/aspect", ASPECTS[i][1])

    def set_gpu_enabled(self, on: bool) -> None:
        """The Hardware acceleration switch; remembered."""
        self.gpu_check.blockSignals(True)
        self.gpu_check.setChecked(bool(on) and gpu.ready())
        self.gpu_check.blockSignals(False)
        gpu.set_enabled(on)
        self._settings.setValue("output/gpu", bool(on))
        self._refresh_path()

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        self.fps_label, self.mbps_label, self.decode_label = QLabel(), QLabel(), QLabel()
        self.battery_label, self.temp_label = QLabel(), QLabel()
        self.vcam_label, self.audio_label = QLabel(), QLabel()
        for w in (self.decode_label, self.battery_label, self.vcam_label, self.audio_label):  # names, errors, phone values
            w.setTextFormat(Qt.TextFormat.PlainText)
        for w in (self.fps_label, self.mbps_label, self.decode_label, self.battery_label,
                  self.temp_label, self.vcam_label, self.audio_label):
            bar.addWidget(w)
        self.usage_icon = QLabel()
        self.usage_icon.setPixmap(theme.tinted_icon("timer", theme.COLORS["text_2"], size=14))
        bar.addPermanentWidget(self.usage_icon)
        self.usage_label = set_props(QLabel(), role="value")
        self.usage_label.setToolTip("How long Pixe11 has been delivering the camera, the phone mic or both")
        bar.addPermanentWidget(self.usage_label)
        self.settings_button = QPushButton()
        self.settings_button.setIcon(QIcon(theme.tinted_icon("gear", theme.COLORS["text_2"], size=16)))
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
        self.settings_panel.check_updates_now.connect(lambda: self.check_updates(manual=True))
        self.settings_panel.auto_updates_changed.connect(self._set_auto_updates)
        self.settings_panel.close_to_tray_changed.connect(self._set_close_to_tray)
        self.settings_panel.allow_old_changed.connect(self.set_allow_old)
        self.settings_panel.choose_capture_dir.connect(self._choose_capture_dir)
        self.settings_panel.open_capture_dir.connect(lambda kind: self._open_folder(self.capture_dir(kind)))
        self._quitting = False
        self._tray: QSystemTrayIcon | None = None
        self._tray_hinted = False
        self._update_tray()
        self._usage_tick = QTimer(self)
        self._usage_tick.setInterval(1000)
        self._usage_tick.timeout.connect(self._show_usage)
        self._usage_tick.start()
        self._show_usage()
        self._reset_stats()

    # -- settings: theme, accent, usage timer --------------------------------

    def _paint_accent_art(self) -> None:
        """Everything drawn in theme colours that a stylesheet can't colour: the icons, the path."""
        for card in self.cards():
            card.refresh_icon()
        if hasattr(self, "settings_button"):
            self.settings_button.setIcon(QIcon(theme.tinted_icon("gear", theme.COLORS["text_2"], size=16)))
            self.usage_icon.setPixmap(theme.tinted_icon("timer", theme.COLORS["text_2"], size=14))
        if hasattr(self, "capture_bar"):
            self.capture_bar.refresh_art()

    def show_settings(self) -> None:
        self.settings_panel.set_state(theme.current_mode(), theme.COLORS["accent"])
        self._show_usage()
        self.settings_panel.set_usage(self.usage_label.text(), self.usage.history)
        self.settings_panel.set_updates(self._settings.value("updates/auto", True, type=bool), self._update_status)
        self.settings_panel.set_close_to_tray(self.close_to_tray())
        self.settings_panel.set_allow_old(self.allow_old())
        self.settings_panel.set_capture_dirs(str(self.capture_dir("photos")), str(self.capture_dir("videos")))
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
        self._update_ascii()  # its "accent colour" text follows the accent
        self.preview.update()
        self.signal_path.update()
        self.centralWidget().update()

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

    # -- update check (updates.py) ----------------------------------------------

    def check_updates(self, manual: bool = False) -> None:
        """Ask GitHub for the latest release on a worker thread: automatically at most every
        CHECK_EVERY_S (and not at all when switched off), or now when the user asks."""
        if not updates.ENABLED:
            return
        if not manual:
            if not self._settings.value("updates/auto", True, type=bool):
                return
            last = self._settings.value("updates/last_check", 0.0, type=float)
            if 0 <= time.time() - last < updates.CHECK_EVERY_S:
                return
        self._settings.setValue("updates/last_check", time.time())
        if manual:
            self.update_notice.hide()
            self._set_update_status("Checking...")
        bridge = self._bridge
        fetch = updates.fetch_latest  # looked up now: the thread may start after a test has put the real one back

        def work() -> None:
            try:
                release, error = fetch(), ""
            except Exception as e:  # offline, timeout, rate limit, bad JSON: quiet unless asked
                release, error = None, str(e) or type(e).__name__
                log.info("update check failed: %s", error)
            bridge.update_checked.emit(release, error, manual)

        threading.Thread(target=work, name="pixe11-update", daemon=True).start()

    def _on_update_checked(self, release, error: str, manual: bool) -> None:
        if error:
            if manual:
                self._set_update_status("Couldn't reach GitHub. Try again later.")
            return
        self._settings.setValue("updates/latest", updates.to_json(release))
        self._show_release(release, manual)
        stamp = time.strftime("%H:%M")
        if release is not None and updates.is_newer(release.version):
            self._set_update_status(f"Pixe11 {release.version} is available (checked {stamp})")
        else:
            self._set_update_status(f"Up to date (checked {stamp})")

    # -- one-click update (installer.py) ----------------------------------------------------------

    def _install_update(self) -> None:
        release, folder = self.update_bar.release, installer.app_dir()
        if release is None or folder is None or self.update_bar.busy:
            return
        if self._recorder.recording:
            self._on_message("Stop the recording before updating.")
            return
        size = f" ({release.size / 1e6:.0f} MB)" if release.size else ""
        answer = QMessageBox.question(
            self, "Update Pixe11",
            f"Download Pixe11 {release.version}{size}, then close Pixe11, swap it in and start it again? "
            "The camera stops for a few seconds.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._update_cancel = threading.Event()
        cancel, bridge = self._update_cancel, self._bridge
        self.update_bar.set_busy("Downloading…")

        def work() -> None:
            zip_path = appdata.data_dir() / "update" / f"Pixe11-{release.version}.zip"
            try:
                installer.download(release, zip_path, lambda d, t: bridge.update_progress.emit(d, t), cancel)
                bridge.update_progress.emit(-1, 0)  # unpacking
                staged, error = installer.stage(zip_path, folder, release.version, release.notes), ""
            except installer.Cancelled:
                staged, error = None, "cancelled"
            except (OSError, installer.UpdateError) as e:
                staged, error = None, str(e) or type(e).__name__
                log.warning("update failed: %s", error)
            finally:
                zip_path.unlink(missing_ok=True)
            bridge.update_staged.emit(staged, error)

        threading.Thread(target=work, name="pixe11-installer", daemon=True).start()

    def _on_update_progress(self, done: int, total: int) -> None:
        if not self.update_bar.busy:
            return
        if done < 0:
            self.update_bar.set_busy("Unpacking…")
        else:
            self.update_bar.set_busy(f"Downloading {100 * done // total}%…" if total else
                                     f"Downloading {done / 1e6:.0f} MB…")

    def _on_update_staged(self, staged, error: str) -> None:
        self.update_bar.set_busy(None)
        if staged is None:
            if error != "cancelled":
                self.update_bar.set_one_click(False)  # the button becomes Download until the next start
                self._on_message(f"Couldn't update: {error}. Use Download on the update bar instead.")
            return
        release, folder = self.update_bar.release, installer.app_dir()
        try:
            installer.launch_swap(staged, folder, release.version)
        except OSError as e:
            self.update_bar.set_one_click(False)
            self._on_message(f"Couldn't start the update: {e}. Use Download on the update bar instead.")
            return
        log.info("updating to %s: quitting for the swap", release.version)
        self.quit_app()

    def _report_last_update(self, result) -> None:
        if result is None:
            return
        if result.ok:
            text = f"Updated to Pixe11 {result.version}."
            if result.cameras_changed:
                text += " The cameras changed too: run Install cameras.cmd in the Pixe11 folder."
            if result.kept:
                text += f" The old copy is still in {result.kept}: it may have files that are not Pixe11's own. " \
                        "Check it, then delete it."
        else:
            self.update_bar.set_one_click(False)  # the button becomes Download until the next start
            text = f"The update to {result.version} did not finish ({result.detail or 'unknown error'}). "
            if result.kept:  # the app folder may have parts of both versions
                text += f"The old files are in {result.kept}. Download Pixe11 again, close Pixe11, then unzip it " \
                        "over your Pixe11 folder. The old files may include your own: check them before you " \
                        "delete that folder."
            else:
                text += "Pixe11 is still the old version; use Download on the update bar."
        log.info("%s", text)
        self._set_update_status(text)
        self.update_notice_label.setText(text)
        self.update_notice.show()

    def _show_saved_release(self) -> None:
        """The last release seen, so a known update shows at start without asking GitHub again."""
        self._show_release(updates.from_json(self._settings.value("updates/latest", "", type=str)), False)

    def _show_release(self, release, manual: bool) -> None:
        """The update strip for a newer release, unless it was skipped (a manual check shows it anyway)."""
        skipped = self._settings.value("updates/skipped", "", type=str)
        if release is not None and updates.is_newer(release.version) and (manual or release.version != skipped):
            self.update_bar.show_release(release)
        else:
            self.update_bar.hide()

    def _set_update_status(self, text: str) -> None:
        self._update_status = text
        if self.settings_panel.isVisible():
            self.settings_panel.set_updates(self._settings.value("updates/auto", True, type=bool), text)

    def _set_auto_updates(self, on: bool) -> None:
        self._settings.setValue("updates/auto", on)
        if on:
            self.check_updates()

    def _reset_stats(self) -> None:
        self._stats = {}
        self._stream_cfg = {}
        self._refresh_path()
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
        """Fill in the address (and the code, for an old version) and connect, as if typed and Connect clicked."""
        self.source_seg.setCurrentIndex(self.source_seg.findData("phone"))
        self.address_edit.setText(address)
        self.code_edit.setText(code)
        self._connect()

    def source_mode(self) -> str:
        return self.source_seg.currentData()

    def _on_source_mode(self, index: int) -> None:
        self.source_pages.setCurrentIndex(index)
        self._settings.setValue("source/mode", self.source_mode())
        if self._connected or self.pair_flow.active:
            self._disconnect()  # one source at a time
        self.message_label.clear()
        self._label_buttons()
        self._sync_usb()
        self._refresh_path()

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
        path, _ = QFileDialog.getOpenFileName(self, "Choose picture or video", start, IMAGE_FILTER)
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
        self.image_label.setText(Path(path).name if path else "No file chosen")

    def set_vcam_enabled(self, on: bool) -> None:
        """The virtual camera switch: off closes the Pixe11 camera (the preview keeps running)."""
        self._pipeline.set_vcam_enabled(on)
        self._settings.setValue("vcam/enabled", bool(on))
        self.vcam_button.setText("Stop virtual camera" if on else "Start virtual camera")
        set_props(self.vcam_button, role="" if on else "primary")
        if not on:
            self.vcam_label.setText("Virtual camera: off")
            self._update_usage(False, self.usage.mic)
        self._refresh_path()

    def allow_old(self) -> bool:
        """Settings: phones with Pixe11 0.5 or older, over the unencrypted protocol with a code."""
        return self._settings.value("security/allow_old", False, type=bool)

    def set_allow_old(self, on: bool) -> None:
        self._settings.setValue("security/allow_old", bool(on))
        self._phone_form.setRowVisible(self.code_edit, bool(on))
        if not on:
            self._settings.remove("security/old_approved")  # turned on again, it asks again
        if not on and self._connected and self.source_mode() == "phone" and self._pipeline.phone_f is None:
            self._disconnect()  # also while it reconnects: this client still may use the old protocol

    def _phone_name(self, key: str) -> str | None:
        """The name of the phone at this address in the list of phones found."""
        for phone in getattr(self, "_usb_list", []):
            if key == usb.ADDRESS_PREFIX + phone.serial:
                return phone.model
        names = [p.name for p in getattr(self, "_wifi_phones", []) if key == f"{p.host}:{p.port}"]
        # Anybody can announce a second name for an address: the name of a saved phone must not disappear behind it.
        return next((n for n in names if self.pair_flow.expected(Target("", 0, key, n))), names[0] if names else None)

    def _old_approved(self) -> list[str]:
        """The addresses where the user said yes to a connection without encryption."""
        try:
            stored = json.loads(self._settings.value("security/old_approved", "[]", type=str))
        except ValueError:
            return []
        return [a for a in stored if isinstance(a, str)] if isinstance(stored, list) else []

    def _may_be_old(self, target: Target) -> bool:
        """Without a saved phone the switch is enough. With one, an unknown address could be that phone, or somebody
        who plays it, so the user decides for each address."""
        return not self.pair_flow.any_saved() or target.key in self._old_approved()

    def _ask_old(self, target: Target) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Not encrypted")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"{target.shown_name} answers without encryption.\n\nIs this a phone with Pixe11 0.5 or older? If it "
                    "is a phone that you have paired, press Cancel: somebody may be pretending to be it.")
        yes = box.addButton("Connect without encryption", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is yes

    def _connect(self) -> None:
        self.pair_flow.cancel()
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
                self._on_message("Choose a picture or video first.")
                return
            self._start_local(ImageSource(path))
            return
        serial = usb.serial_of(self.address_edit.text())
        addr = parse_address(self.address_edit.text()) if serial is None else None
        if serial is not None:
            port = self._usb.port_for(serial) or self._usb.ensure_forward(serial)
            if port is None:
                self._on_message("That phone isn't on the USB cable now. Plug it in, unlock it and allow "
                                 "USB debugging, then press Start on it.")
                return
            addr = ("127.0.0.1", port)
            key = usb.ADDRESS_PREFIX + serial
        elif addr is not None:
            key = f"{addr[0]}:{addr[1]}"
        if addr is None:
            self._on_message("Enter the phone's IP address (and optionally :port).")
            return
        self._settings.setValue("host", self.address_edit.text().strip())
        if self.allow_old():
            self._settings.setValue("code", self.code_edit.text().strip())
        self._connect_phone(Target(*addr, key, self._phone_name(key)))

    def _connect_phone(self, target: Target) -> None:
        self._target = target
        code = self.code_edit.text().strip()
        self.message_label.clear()
        self._connected = True
        self._update_buttons()
        log.info("connecting to %s:%d", target.host, target.port)
        self._pipeline.connect(target.host, target.port, code, tokens=self.pair_flow.tokens(),
                               allow_old=self.allow_old() and len(code) == 4 and self._may_be_old(target), paired=self.pair_flow.known(target))

    def _on_paired(self, target: Target) -> None:
        if target is self._target and self.source_mode() == "phone" and not self._connected:
            self._connect_phone(target)

    def _on_phone_refused(self, state: str, f: bytes | None) -> None:
        """The client gave up for a reason that the user can solve here."""
        target = self._target
        if state == "not_paired":
            self.pair_flow.open(target, f)
        elif self.pair_flow.known(target) or not self.allow_old():
            text = "Update Pixe11 on the phone. This version is not encrypted."
            if not self.pair_flow.known(target):
                text += " To use it anyway, turn on \"Allow old versions\" in Settings (the gear)."
            self._on_message(text)
        elif len(self.code_edit.text().strip()) != 4:
            self._on_message("This phone has an old version. Enter the 4-digit code shown on it.")
        elif self._may_be_old(target):
            self._on_message("The phone does not allow old versions. Update Pixe11 on both, or allow them on the phone.")
        elif self._ask_old(target):
            self._settings.setValue("security/old_approved", json.dumps([*self._old_approved(), target.key][-50:]))
            self._connect_phone(target)

    def _start_local(self, source) -> None:
        self.message_label.clear()
        self.controls.set_hello(None)  # the phone's controls do not apply
        self._connected = True
        self._update_buttons()
        self.state_label.setText(f"Starting {source.name}...")
        log.info("starting source %s", source.name)
        self._pipeline.start_source(source)

    def _disconnect(self) -> None:
        self.pair_flow.cancel()
        self._connected = False
        if self._recorder.recording:
            self._stop_recording()  # the video ends with the stream
        self._pipeline.disconnect()
        self._update_buttons()
        self._stop_usage()
        self.preview.clear()
        self._update_capture()

    # -- photo and video capture (capture.py) ---------------------------------------------------

    CAPTURE_DEFAULTS = {"photos": default_photos_dir, "videos": default_videos_dir}
    ENCODER_NAMES = {"h264_nvenc": "NVIDIA GPU encoder", "h264_amf": "AMD GPU encoder",
                     "h264_qsv": "Intel GPU encoder", "libx264": "CPU encoder"}

    def capture_dir(self, kind: str) -> Path:
        """Where photos / videos are saved: the user's choice (settings), else Pictures\\Pixe11 / Videos\\Pixe11."""
        saved = self._settings.value(f"capture/{kind}_dir", "", type=str)
        return Path(saved) if saved else self.CAPTURE_DEFAULTS[kind]()

    def _choose_capture_dir(self, kind: str) -> None:
        self.settings_panel.hide()  # the folder dialog would close the popup anyway
        current = self.capture_dir(kind)
        start = str(current if current.exists() else current.parent)
        folder = QFileDialog.getExistingDirectory(self, f"Save {kind} to", start)
        if folder:
            self._settings.setValue(f"capture/{kind}_dir", folder)
            log.info("%s are saved to %s", kind, folder)
        self.show_settings()

    def _update_capture(self) -> None:
        self.capture_bar.set_available(self._connected and self.preview.has_frame())

    def take_photo(self) -> None:
        """Save the next output frame (what apps get, after every effect) as a PNG."""
        if not self.capture_bar.photo_button.isEnabled():
            return
        self.preview.flash()
        folder, bridge = self.capture_dir("photos"), self._bridge

        def save(buf, w, h):  # worker thread: hand the encoding to a thread of its own, the video goes on
            def run():
                try:
                    bridge.photo_saved.emit(str(save_photo(buf, w, h, folder)), "")
                except Exception as e:
                    log.exception("photo not saved")
                    bridge.photo_saved.emit("", str(e) or type(e).__name__)
            threading.Thread(target=run, name="phonecam-photo", daemon=True).start()

        self._pipeline.take_photo(save)

    def _on_photo_saved(self, path: str, error: str) -> None:
        if error:
            self.capture_bar.show_saved(f"Photo not saved: {error}", error=True)
            return
        self._last_capture = Path(path)
        self.capture_bar.show_saved(f"Saved {self._last_capture.name}", openable=True)
        log.info("photo saved: %s", path)

    def toggle_recording(self) -> None:
        if self._recorder.recording:
            self._stop_recording()
        elif self.capture_bar.photo_button.isEnabled() and not self._saving_video:
            self._start_recording()

    def _start_recording(self) -> None:
        size = self._pipeline.output_size
        if size is None:
            return
        fps = int(self._stream_cfg.get("fps") or round(float(self._stats.get("fps", 0) or 0)) or 30)
        phone = bool(self._stream_cfg)  # the phone is the source: its mic goes into the video
        try:
            self._recorder.start(self.capture_dir("videos"), size[0], size[1], fps, audio=phone)
        except Exception as e:
            log.exception("recording did not start")
            self.capture_bar.show_saved(f"Recording didn't start: {e}", error=True)
            return
        self._pipeline.set_recorder(self._recorder)
        self.capture_bar.set_recording(True)
        self.capture_bar.show_saved(f"Recording · {self.ENCODER_NAMES.get(self._recorder.encoder, self._recorder.encoder)}")
        self._rec_tick.start()

    def _show_recording(self) -> None:
        if self._recorder.failed:  # the disk is full, the drive is gone...: _on_recording_done says why
            self._stop_recording()
        elif self._recorder.recording:
            self.capture_bar.set_recording(True, self._recorder.elapsed())

    def _stop_recording(self) -> None:
        """Stop taking frames now; the file is finished on a thread (the encoder empties its queue)."""
        self._pipeline.set_recorder(None)
        self._rec_tick.stop()
        self.capture_bar.set_recording(False)
        self.capture_bar.show_saved("Saving the video...")
        self._saving_video = True
        recorder, bridge = self._recorder, self._bridge
        threading.Thread(target=lambda: bridge.recording_done.emit(recorder.stop()), name="phonecam-rec-stop",
                         daemon=True).start()

    def _on_recording_done(self, result: RecordingResult | None) -> None:
        self._saving_video = False
        self._update_capture()
        if result is None:
            return
        if result.kept:
            self._last_capture = result.path
        if result.error:
            start = "The recording could not be finished" if result.at_stop else "Recording stopped"
            end = (f"The part before that is in {result.path.name}." if result.playable
                   else f"{result.path.name} may not play." if result.kept else "Nothing could be saved.")
            self.capture_bar.show_saved(f"{start}: {result.error}. {end}", error=True, openable=result.kept)
            return
        dropped = f" · {result.dropped} frames dropped" if result.dropped else ""
        self.capture_bar.show_saved(f"Saved {result.path.name} · {format_duration(result.seconds)}{dropped}",
                                    openable=True)

    def _open_last_capture(self) -> None:
        """Explorer with the last photo or video selected."""
        path = self._last_capture
        if path is None:
            return
        if os.name == "nt" and path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            self._open_folder(path.parent)

    def _open_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.capture_bar.show_saved(f"Can't open {folder}: {e}", error=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _update_buttons(self) -> None:
        busy = self._connected or self.pair_flow.active
        self.connect_button.setEnabled(not busy)
        self.disconnect_button.setEnabled(busy)
        self._sync_usb()
        self._refresh_path()

    def _on_cable(self) -> bool:
        """The address field names a phone on a USB cable (adb or tethering)."""
        text = self.address_edit.text()
        addr = parse_address(text)
        return usb.serial_of(text) is not None or (
            addr is not None and addr[0] in [p.host for p in self._tethered_phones()])

    def _sync_usb(self) -> None:
        """adb is polled while the phone page is shown and nothing is connected, or a USB phone is."""
        watcher = getattr(self, "_usb", None)
        if watcher is not None:
            on_usb = usb.serial_of(self.address_edit.text()) is not None  # keeps the forward up through a replug
            watcher.set_enabled(self.source_mode() == "phone" and (not self._connected or on_usb))
        tethers = getattr(self, "_tether", None)
        if tethers is not None:  # goes on while streaming: that is when the internet warning matters
            tethers.set_enabled(self.source_mode() == "phone", probe=not self._connected)

    # -- signal path: SOURCE -> PIXE11 -> OUTPUT, from real state only -------------------------

    def _refresh_path(self) -> None:
        path = getattr(self, "signal_path", None)
        if path is None or not hasattr(self, "gpu_check"):
            return  # still building the window
        s = self._stats if self._connected else {}
        state = self._last_state if self._connected else "stopped"
        tone = STATE_TONE.get(state, "idle")
        fps = float(s.get("fps", 0) or 0)
        flowing = self._connected and tone == "live" and fps > 0
        set_props(self.state_dot, tone=tone if self._connected or tone == "error" else "idle")

        mode = self.source_mode()
        if mode == "phone":
            title = "Phone"
            cfg = self._stream_cfg
            lines = [self.address_edit.text().strip() or "no address"]
            if cfg.get("width"):
                lines = [f"{str(cfg.get('codec', '')).upper()} {cfg['width']}×{cfg['height']} · {cfg.get('fps', '--')} fps"]
            if s and "fps" in s:
                lines.append(f"{fps:.1f} fps · {float(s.get('mbps', 0)):.1f} Mbit/s")
            elif self._connected:
                lines.append(STATE_TEXT.get(state, state).lower())
            path.set_link(0, "usb · tcp" if self._on_cable() else "wi-fi · tcp")
        else:
            title = s.get("source") or (self.webcam_combo.currentText() or "Webcam" if mode == "webcam"
                                        else self.image_label.text() or "Media")
            lines = ["webcam on this pc" if mode == "webcam" else "picture, gif or video"]
            if s and "fps" in s:
                lines.append(f"{fps:.1f} fps")
            path.set_link(0, "local")
        path.set_node(0, title, lines, tone if self._connected else "idle",
                      icon={"phone": "phone", "webcam": "webcam"}.get(mode, "image"))

        look = LOOKS_BY_KEY.get(self._settings.value("look/key", "", type=str))
        engine = [("HW decode · " if s.get("hw") and "source" not in s else "")
                  + ("GPU" if s.get("gpu") else "GPU ready" if not s and self.gpu_check.isChecked() else "CPU")]
        if self._cube_name:
            engine.append(f"lut {self._cube_name}")
        if s.get("depth"):
            engine.append(f"Depth: {s['depth']}")
        path.set_node(1, look.name if look else "No look", engine, "live" if flowing else "idle")
        path.set_link(1, "nv12")

        vcam_on = self._pipeline.vcam_enabled
        cam, mic = bool(s.get("camera_active")), bool(s.get("mic_active"))
        size = self._pipeline.output_size if flowing else None
        out = [(f"{size[0]}×{size[1]} · " if size else "")
               + ("camera in use" if cam else "camera ready" if vcam_on else "camera off"),
               "phone mic → vb-cable" if mic else "mic idle"]
        vcam = str(s.get("vcam", ""))
        out_tone = ("live" if cam or mic else "wait" if vcam.startswith("unavailable")
                    else "ok" if vcam_on and flowing else "idle")
        path.set_node(2, "Pixe11 camera" if vcam_on else "Camera off", out, out_tone)
        path.set_flow(flowing)

    def _send_control(self, cmd: dict) -> None:
        if not self._pipeline.send_control(cmd):
            log.info("control not sent (not streaming): %s", cmd)

    # -- slots (GUI thread) -------------------------------------------------

    def _on_preview(self) -> None:
        img = self._bridge.take_preview()
        if img is not None and self._connected:
            self.preview.set_frame(img)
            self._update_capture()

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
        self.controls.set_voice_problem(s.get("voice_problem", ""))
        if "focus_diopters" in s:
            self.controls.show_phone_focus(s["focus_diopters"])
        if s.get("phone_video") is False:
            self.preview.clear()  # mic only: no stale last frame
            self._update_capture()
        self.vcam_label.setText(f"Virtual camera: {s.get('vcam', '--')}")
        if self._depth_est is not None:
            self.controls.depth_section.set_status(f"Depth: {s['depth']}" if "depth" in s else
                                                   "Starting the depth model..." if not self._depth_est.ready else "")
        self.audio_label.setText(f"Mic: {s.get('audio', '--')}")
        self._update_usage(bool(s.get("camera_active")), bool(s.get("mic_active")))
        self._stats = s
        self._refresh_path()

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
        # the phone starts each session with its mic on: tell it the choice made here
        self._send_control({"cmd": "mic", "on": self.controls.mic_check.isChecked()})

    def _on_voice_changed(self, voice: str, strength: int) -> None:
        self._settings.setValue("audio/voice", voice)
        self._settings.setValue("audio/voice_strength", strength)
        self._apply_voice()

    def _apply_voice(self) -> None:
        c = self.controls
        self._pipeline.set_voice(c.voice_combo.currentData() == "noise", c.voice_strength.value() / 100)

    def _on_config(self, cfg: dict) -> None:
        if not self._connected:
            return  # queued before Disconnect; would show stale data
        self.controls.set_config(cfg)
        self._stream_cfg = dict(cfg)
        self._refresh_path()

    def _on_state(self, state: str) -> None:
        log.info("connection state: %s", state)
        if not (state == "stopped" and self._last_state in _GAVE_UP):
            self.state_label.setText(STATE_TEXT.get(state, state))
        self._last_state = state
        f = self._pipeline.phone_f
        if state == "streaming" and self._connected and self.source_mode() == "phone" and self._target is not None:
            if f is None:
                self.state_label.setText(f"{STATE_TEXT[state]} · Not encrypted")
            else:
                self.pair_flow.remember(self._target, f)
        self._refresh_path()
        if state in _GAVE_UP:
            refused = self._connected and state in ("not_paired", "update_needed") and self._target is not None
            self._disconnect()  # the source gave up; free the worker threads and devices
            if refused:
                self._on_phone_refused(state, f)
        if state in ("stopped", *_GAVE_UP):
            self.controls.set_hello(None)
            self.preview.clear()
            self._update_capture()
            self._reset_stats()
            self._stop_usage()

    def _on_phones(self, phones: list[FoundPhone]) -> None:
        self._wifi_phones = phones
        self._fill_phone_list()

    def _on_usb_phones(self, phones: list[usb.UsbPhone]) -> None:
        self._usb_list = phones
        self._fill_phone_list()
        self._show_usb_hint()

    def _on_tethered(self, state: tether.TetherState) -> None:
        self._tether_state = state
        self._fill_phone_list()
        self._refresh_path()
        self._show_usb_hint()
        through_phone = state.internet_index is not None
        self.internet_hint.setVisible(through_phone)
        self.internet_button.setVisible(through_phone)

    def _show_usb_hint(self) -> None:
        lines = [f"{p.model} on USB: {p.hint}." for p in getattr(self, "_usb_list", []) if not p.ready and p.hint]
        if any(not p.listening for p in self._tethered_phones()):
            lines.append("USB tethering is on: open Pixe11 on the phone and press Start.")
        self.usb_hint.setText("\n".join(lines))
        self.usb_hint.setVisible(bool(lines))

    def _tethered_phones(self) -> tuple[tether.TetheredPhone, ...]:
        return getattr(self, "_tether_state", tether.TetherState()).phones

    def _keep_internet(self) -> None:
        index = getattr(self, "_tether_state", tether.TetherState()).internet_index
        if index is None:
            return
        self.internet_button.setEnabled(False)

        def work() -> None:  # the UAC prompt blocks until it is answered
            try:
                ok = tether.prefer_other_internet(index)
            except OSError:
                log.exception("could not change the interface metric")
                ok = False
            self._bridge.metric_done.emit(ok)

        threading.Thread(target=work, name="pixe11-metric", daemon=True).start()

    def _on_metric_done(self, ok: bool) -> None:
        """The warning stays until a poll sees that Windows really changed the route."""
        self.internet_button.setEnabled(True)
        if not ok:
            self._on_message("Nothing was changed: Windows needs your permission for that. "
                             "You can also turn off mobile data on the phone.")
        self._tether.poll_now()

    def _fill_phone_list(self) -> None:
        """USB phones first (no Wi-Fi needed), then the ones found on the network."""
        self.phone_list.clear()
        for phone in getattr(self, "_usb_list", []):
            if phone.ready:
                item = QListWidgetItem(f"{phone.model} (USB)\nUSB cable")
                item.setData(Qt.ItemDataRole.UserRole, usb.ADDRESS_PREFIX + phone.serial)
                self.phone_list.addItem(item)
        tethered = [p.host for p in self._tethered_phones() if p.listening]
        for host in tethered:
            item = QListWidgetItem(f"Phone (USB tethering)\n{host}:{DEFAULT_PORT}")
            item.setData(Qt.ItemDataRole.UserRole, f"{host}:{DEFAULT_PORT}")
            self.phone_list.addItem(item)
        for phone in getattr(self, "_wifi_phones", []):
            if phone.host in tethered:
                continue
            old = "" if phone.tls else " (old version)"
            item = QListWidgetItem(f"{phone.name}{old}\n{phone.host}:{phone.port}")
            item.setData(Qt.ItemDataRole.UserRole, f"{phone.host}:{phone.port}")
            self.phone_list.addItem(item)

    def _show_usb_help(self) -> None:
        missing = usb.find_adb() is None
        box = QMessageBox(self)
        box.setWindowTitle("USB cable")
        box.setIcon(QMessageBox.Icon.Information)
        text = ("Plug the phone into this PC, open Pixe11 on it and press Start. It appears in the list with "
                "\"USB\"; pick it and Connect. No Wi-Fi needed. There are two ways:\n\n"
                "1. USB tethering (simple). On the phone: Settings › Hotspot & tethering › USB tethering. Turn it on "
                "again after you unplug the cable. Some mobile plans don't allow it.\n\n"
                "2. USB debugging. " + usb.ENABLE_HINT +
                " The first time, the phone asks to allow this PC: tap Allow.")
        if missing:
            text += ("\n\nWay 2 uses Google's adb tool, which isn't on this PC. "
                     "Download it from Google (about 7 MB, kept in Pixe11's data folder)?")
            get = box.addButton("Download adb", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        else:
            get = None
            box.addButton(QMessageBox.StandardButton.Ok)
        box.setText(text)
        box.exec()
        if get is not None and box.clickedButton() is get:
            self.usb_button.setEnabled(False)
            self._on_message("Downloading adb from Google…")
            threading.Thread(target=self._download_adb, name="pixe11-adb", daemon=True).start()
        self._usb.poll_now()
        self._tether.poll_now()

    def _download_adb(self) -> None:
        try:
            usb.download_adb()
            error = ""
        except (OSError, ValueError) as e:
            error = str(e) or type(e).__name__
        self._bridge.adb_downloaded.emit(error)

    def _on_adb_downloaded(self, error: str) -> None:
        self.usb_button.setEnabled(True)
        if error:
            self._on_message(f"Couldn't download adb: {error}")
        else:
            self._on_message("adb is ready. Plug the phone in and allow USB debugging on it.")
            self._usb.poll_now()

    def _on_phone_clicked(self, item: QListWidgetItem) -> None:
        self.address_edit.setText(item.data(Qt.ItemDataRole.UserRole))

    def _on_preview_clicked(self, x: float, y: float) -> None:
        if not self.controls.focus_point_enabled() or not self._pipeline.visible(x, y):  # not on an aspect bar
            return
        # The preview shows the output, so invert what was really applied (incl. the phone's rotation).
        size = self._pipeline.output_size
        if size is not None:  # undo the lens, then Zoom & Pan, then the rotation and mirroring
            point = self._pipeline.unlens(x, y)
            if point is None:  # outside the lens circle: nothing there to focus on
                return
            x, y = unzoom(*point, self._pipeline.zoom_crop(*size), *size)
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
        self._refresh_path()

    # -- film, detail and frame effects (the look's + the Effects card's, per frame) ------------

    def _update_film(self) -> None:
        """Build the per-frame effects processor (look + sliders) on a worker thread and warm its
        grain/vignette textures for the current frame size, so swapping it in never stalls the
        video. One at a time; changes meanwhile are folded into one follow-up."""
        if self._restoring:
            return
        adj = ascii_fx.without(self.controls.effects())  # ASCII is _update_ascii's: no new look processor for it
        z = (adj.fx_zoom, adj.fx_pan_x, adj.fx_pan_y)
        self._pipeline.set_zoom(*z)  # instant: no preparation needed
        self._pipeline.set_lens(adj.fx_lens, int(adj.fx_lens_mode))  # its map is built off the video thread
        self._update_depth(adj)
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

        threading.Thread(target=work, name="pixe11-film", daemon=True).start()

    # -- depth (depth.py: an AI depth map as colours or fog) ------------------------------------------

    def _update_depth(self, adj: Adjustments) -> None:
        """Depth on: the model's estimator running and the effect's tables in the pipeline. A missing model
        is downloaded only after the user says yes, when they switch Depth on; at start-up, or when anything
        else gets here (a look change, a finished effects build), Depth just goes off."""
        switched_on, self._depth_was_on = bool(adj.depth) and not self._depth_was_on, bool(adj.depth)
        if not adj.depth or self._depth_closed:
            self._stop_depth()
            return
        if not depth.model_ready():
            self._pipeline.set_depth(None, None)
            if self._depth_cancel is not None:  # downloading: Depth starts when it is done
                return
            question = (f"Depth needs a one-time 50 MB download ({depth.MODEL_NAME}, {depth.MODEL_LICENCE}).\n\n"
                        "It is saved on this PC and runs here; no video leaves the PC. Download it now?")
            if self._depth_can_ask and switched_on and self._ask_yes("Depth", question):
                self._start_depth_download()
            else:
                self._depth_off()
            return
        est = self._depth_est
        if est is None:
            est = self._depth_est = self._depth_estimator()
            est.on_error = self._bridge.depth_error.emit
            est.start()
            self.controls.depth_section.set_status("Starting the depth model...")
        accent = QColor(theme.COLORS["accent"])
        self._pipeline.set_depth(est, depth.effect_tables(adj, (accent.redF(), accent.greenF(), accent.blueF())))

    def _stop_depth(self) -> None:
        self._pipeline.set_depth(None, None)
        cancel, self._depth_cancel = self._depth_cancel, None
        if cancel is not None:
            cancel.set()
        est, self._depth_est = self._depth_est, None
        if est is not None:
            est.stop(timeout=1.0)
        self.controls.depth_section.set_status("")

    def _depth_off(self) -> None:
        """Turn the Depth switch off (saved, as if the user had), keeping its other settings."""
        adj = self.controls.effects().with_value("depth", 0.0)
        self.controls.set_effects(adj)
        self.apply_effects(adj)

    def _start_depth_download(self) -> None:
        cancel = self._depth_cancel = threading.Event()
        self.controls.depth_section.set_status("Downloading the depth model...")
        step = [-1]

        def progress(done: int, total: int) -> None:
            if done >> 20 != step[0]:  # about once a megabyte
                step[0] = done >> 20
                self._bridge.depth_progress.emit(done, total)

        def work() -> None:
            error = ""
            try:
                self._depth_download(progress=progress, cancel=cancel)
            except depth.DownloadCancelled:
                error = "cancelled"
            except Exception as e:
                error = str(e) or type(e).__name__
            try:
                self._bridge.depth_downloaded.emit(cancel, error)
            except RuntimeError:  # the window closed meanwhile
                pass

        threading.Thread(target=work, name="pixe11-depth-download", daemon=True).start()

    def _on_depth_progress(self, done: int, total: int) -> None:
        if self._depth_cancel is not None:
            self.controls.depth_section.set_status(
                f"Downloading the depth model: {done / 1e6:.0f} of {total / 1e6:.0f} MB")

    def _on_depth_downloaded(self, cancel, error: str) -> None:
        if cancel is not self._depth_cancel:
            return  # switched off (cancelled) meanwhile
        self._depth_cancel = None
        self.controls.depth_section.set_status("")
        if error:
            self._warn("Depth", f"The depth model could not be downloaded: {error}")
            self._depth_off()
            return
        self._update_depth(self.controls.effects())

    def _on_depth_error(self, text: str) -> None:
        if self._depth_est is None:
            return  # already off
        self._on_message(text)
        self._depth_off()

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

        threading.Thread(target=work, name="pixe11-colour", daemon=True).start()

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
        self._update_ascii()

    def _update_ascii(self) -> None:
        """The ASCII effect for the current settings (ascii_fx: its glyph atlas is drawn here, a few ms),
        or none while it is off. The custom characters are remembered as effects/ascii_text."""
        text = self.controls.ascii_section.text()
        self._settings.setValue("effects/ascii_text", text)
        params = ascii_fx.params(self.controls.effects(), text, theme.COLORS["accent"])
        if params == getattr(self, "_ascii_params", None):
            return
        self._ascii_params = params
        try:
            self._pipeline.set_ascii(ascii_fx.AsciiRenderer(params) if params is not None else None)
        except Exception:
            log.exception("ASCII effect failed")
            self._pipeline.set_ascii(None)

    # -- presets ----------------------------------------------------------

    def _ask_text(self, title: str, label: str, text: str = "") -> str | None:
        value, ok = QInputDialog.getText(self, title, label, text=text)
        return value if ok else None

    def _on_focus_moved(self, *_args) -> None:
        c = QColor(theme.COLORS["accent"])
        self._pipeline.set_peaking((c.red(), c.green(), c.blue()))
        self._peaking_off.start()

    def _on_overlay_drag_started(self, x: float, y: float) -> None:
        i = self._overlays.layer_at(x, y)
        layers = self.controls.overlays.layers()
        self._overlay_drag = (i, x, y, layers[i].dx, layers[i].dy) if i is not None and i < len(layers) else None

    def _on_overlay_dragged(self, x: float, y: float) -> None:
        if self._overlay_drag is None:
            return
        i, x0, y0, dx0, dy0 = self._overlay_drag
        self.controls.overlays.move_layer(i, dx0 + round((x - x0) * 1000), dy0 + round((y - y0) * 1000))

    def _on_overlay_drag_finished(self) -> None:
        if self._overlay_drag is not None:
            self._overlay_drag = None
            self._save_overlays(self.controls.overlays.layers())

    def _save_overlays(self, layers: list) -> None:
        self._settings.setValue("overlays/layers", json.dumps(overlay.layers_to_json(layers)))

    def _on_overlays_changed(self, layers: list, save: bool = True) -> None:
        self._overlays.set_layers(layers)
        self.controls.overlays.set_errors(self._overlays.errors)
        if save and self._overlay_drag is None:  # a drag saves once, when it ends
            self._save_overlays(layers)

    def _show_cable_howto(self) -> None:
        """The phone mic plays into VB-Cable, which isn't installed: how to get it."""
        box = QMessageBox(self)
        box.setWindowTitle("Phone microphone")
        box.setText("The phone microphone needs VB-CABLE, a free virtual audio cable.")
        box.setInformativeText(
            "1. Download VB-CABLE from vb-audio.com/Cable and run its installer as administrator.\n"
            "2. Restart the PC if it asks, then restart Pixe11 and tick Phone microphone again.\n"
            "3. Optional: run pc\\tools\\rename_mic.ps1 so Zoom, Teams and Discord list it as "
            "\"Pixe11 Microphone\".")
        download = box.addButton("Open download page", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is download:
            QDesktopServices.openUrl(QUrl("https://vb-audio.com/Cable/"))

    def _plain_box(self, icon: QMessageBox.Icon, title: str, text: str,
                   buttons: QMessageBox.StandardButton) -> QMessageBox.StandardButton:
        """A message box that shows `text` as written (it can quote a preset file or a download error)."""
        box = QMessageBox(self)
        box.setIcon(icon)
        box.setWindowTitle(title)
        box.setStandardButtons(buttons)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.exec()
        answer = box.standardButton(box.clickedButton())
        box.deleteLater()
        return answer

    def _warn(self, title: str, text: str) -> None:
        self._plain_box(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok)

    def _ask_yes(self, title: str, text: str) -> bool:
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        return self._plain_box(QMessageBox.Icon.Question, title, text, yes | no) == yes

    def _ask_open_path(self) -> str:
        path, _ = QFileDialog.getOpenFileName(self, "Import preset", "", "Pixe11 presets (*.json);;All files (*)")
        return path

    def _ask_save_path(self, name: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, "Export preset", f"{name}.json", "Pixe11 presets (*.json)")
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

    def _preset_text(self, preset: Preset | None) -> None:
        """The preset's ASCII text and overlay layers, when it has them (otherwise the current ones stay)."""
        if preset is not None and preset.text:
            self.controls.ascii_section.set_text(preset.text)
        if preset is not None and preset.overlays:
            self.controls.overlays.set_layers(list(preset.overlays))
            self._on_overlays_changed(self.controls.overlays.layers())

    def _activate_preset(self, name: str) -> None:
        """Put a preset's values on the sliders (zoom and pan stay) and make it the current one."""
        self._refresh_presets(name)
        self.controls.set_effects(apply_preset(self.presets.get(name), self.controls.effects()))
        self._preset_text(self.presets.get(name))
        self.apply_effects(self.controls.effects())

    def _on_preset_selected(self, name: str) -> None:
        self.presets.refresh()  # the files may have changed outside the app
        preset = self.presets.get(name) if name else None
        if name and preset is None:
            self._refresh_presets("")  # the sliders keep their values
            self._warn("Preset", f'The preset "{name}" no longer exists.')
            return
        self.controls.set_effects(apply_preset(preset, self.controls.effects()))
        self._preset_text(preset)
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
            self._warn(title, err)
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
            self._warn(title, err)
            text = name
        try:
            self.presets.save(from_adjustments(name, self.controls.effects(), self.controls.ascii_section.text(),
                                               self.controls.overlays.layers()))
        except (PresetError, OSError) as e:
            self._warn(title, str(e))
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
            self.presets.save(from_adjustments(p.name, self.controls.effects(), self.controls.ascii_section.text(),
                                               self.controls.overlays.layers()))
        except (PresetError, OSError) as e:
            self._warn("Save preset", str(e))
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
            self._warn("Rename preset", str(e))
            return
        self._refresh_presets(new)

    def _on_preset_delete(self) -> None:
        p = self._current_user_preset()
        if p is None or not self._ask_yes("Delete preset", f'Delete the preset "{p.name}"?'):
            return
        try:
            self.presets.delete(p.name)
        except (PresetError, OSError) as e:
            self._warn("Delete preset", str(e))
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
            self._warn("Export preset", str(e))

    def _on_preset_import(self) -> None:
        path = self._ask_open_path()
        if not path:
            return

        def keep_overlays(layers: tuple) -> bool:
            paths = "\n".join(layer.path for layer in layers[:8])  # a long list would push the buttons off screen
            if len(layers) > 8:
                paths += f"\nand {len(layers) - 8} more"
            return self._ask_yes("Import preset", "This preset puts these files from your PC on the camera:\n\n"
                                 f"{paths}\n\nUse them? No imports the colours and effects only.")

        try:
            imported = self.presets.import_file(Path(path), keep_overlays)
        except (PresetError, OSError) as e:
            self._warn("Import preset", str(e))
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
        self._refresh_path()
        self._on_message(f"LUT loaded: {self._cube_name}", error=False)
        return True

    def _clear_lut(self) -> None:
        if self.message_label.text().startswith("LUT loaded"):
            self.message_label.clear()  # no longer true
        self._cube, self._cube_name = None, ""
        self._settings.remove("output/lut_path")
        self.controls.set_lut_name(None)
        self._update_colour()
        self._refresh_path()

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

    # -- window: one instance, close to the tray ------------------------------

    def close_to_tray(self) -> bool:
        return self._settings.value("window/close_to_tray", False, type=bool)

    def _set_close_to_tray(self, on: bool) -> None:
        self._settings.setValue("window/close_to_tray", on)
        self._update_tray()

    def _update_tray(self) -> None:
        """The tray icon is there only while closing hides to it."""
        want = self.close_to_tray() and QSystemTrayIcon.isSystemTrayAvailable()
        if want and self._tray is None:
            self._tray = QSystemTrayIcon(self.windowIcon(), self)
            self._tray.setToolTip("Pixe11")
            menu = QMenu(self)
            show = QAction("Open Pixe11", menu)
            show.triggered.connect(self.bring_to_front)
            quit_ = QAction("Quit", menu)
            quit_.triggered.connect(self.quit_app)
            menu.addAction(show)
            menu.addSeparator()
            menu.addAction(quit_)
            self._tray.setContextMenu(menu)
            self._tray.activated.connect(self._tray_activated)
        if self._tray is not None:
            self._tray.setVisible(want)
        app = QCoreApplication.instance()
        if hasattr(app, "setQuitOnLastWindowClosed"):  # a dialog closing while we're hidden mustn't end the app
            app.setQuitOnLastWindowClosed(not want)

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.bring_to_front()

    def bring_to_front(self) -> None:
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def on_second_launch(self, msg: dict) -> None:
        """Pixe11 was started again: show this window (and connect, if that launch asked to)."""
        self.bring_to_front()
        if msg.get("connect"):
            self.connect_to(str(msg["connect"]), str(msg.get("code") or ""))

    def quit_app(self) -> None:
        self._quitting = True
        if self.close():  # a hidden window's close doesn't end the app on its own
            QCoreApplication.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting and self._tray is not None and self._tray.isVisible():
            event.ignore()  # keep running: the camera and mic stay live
            self.hide()
            if not self._tray_hinted:
                self._tray_hinted = True
                self._tray.showMessage("Pixe11 is still running",
                                       "It's in the system tray. Right-click the icon to quit.",
                                       self.windowIcon(), 4000)
            return
        if self._tray is not None:
            self._tray.hide()
        self._browser.stop()
        self._usb.stop()
        self._tether.stop()
        self._depth_closed = True
        self._stop_depth()
        if self._recorder.recording:  # finish the file before the app ends
            self._pipeline.set_recorder(None)
            self._recorder.stop()
        self._disconnect()
        self._overlays.close()
        self._settings.sync()
        super().closeEvent(event)
