"""PhoneCam desktop window: phone list and connection (left), preview (centre),
camera controls (right, see controls.py) and a status bar.

Pipeline and discovery callbacks arrive on worker threads; `_Bridge` re-emits them as Qt
signals so every widget update happens on the GUI thread.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import QCloseEvent, QImage, QMouseEvent, QPainter, QPaintEvent, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .controls import ControlPanel
from .discovery import FoundPhone, PhoneBrowser
from .lut import CubeError, Nv12Lut, load_cube
from .pipeline import Pipeline, preview_to_stream
from .theme import mono, qcolor, set_props
from .widgets import Card

log = logging.getLogger("phonecam.ui")

DEFAULT_PORT = 4747
STATE_TEXT = {
    "connecting": "Connecting...",
    "streaming": "Streaming",
    "reconnecting": "Connection lost - reconnecting...",
    "auth_failed": "Wrong code - check the code shown on the phone",
    "rate_limited": "Too many wrong codes - pairing is locked on the phone for now",
    "stopped": "Disconnected",
}

_AUTH_FAILURES = ("auth_failed", "rate_limited")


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
            p.setPen(qcolor("text_3"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No video")
        else:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(rect, self._img)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        rect = self._image_rect()
        pos: QPointF = event.position()
        if rect is not None and rect.contains(pos) and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit((pos.x() - rect.x()) / rect.width(), (pos.y() - rect.y()) / rect.height())


class MainWindow(QMainWindow):
    def __init__(self, pipeline: Pipeline | None = None, browser_factory=PhoneBrowser,
                 settings: QSettings | None = None):
        super().__init__()
        self.setWindowTitle("PhoneCam")
        self.resize(1500, 820)
        self._pipeline = pipeline if pipeline is not None else Pipeline()
        self._settings = settings if settings is not None else QSettings("PhoneCam", "PhoneCam")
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
        self._lut: Nv12Lut | None = None
        self.controls.lut_load_requested.connect(self._choose_lut)
        self.controls.lut_clear_requested.connect(self._clear_lut)
        self.controls.lut_strength_changed.connect(self._on_lut_strength)
        self.controls.set_lut_strength_pct(self._settings.value("output/lut_strength", 100, type=int))
        scroll = QScrollArea()
        scroll.setWidget(self.controls)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(self.controls.sizeHint().width() + scroll.verticalScrollBar().sizeHint().width()
                             + 2 * scroll.frameWidth())
        layout.addWidget(scroll)
        self.setCentralWidget(central)
        self._build_status_bar()
        self._update_buttons()
        lut_path = self._settings.value("output/lut_path", "", type=str)
        if lut_path:
            self.load_lut(lut_path)

        self._browser = browser_factory(self._bridge.phones.emit)
        self._browser.start()

    # -- construction ---------------------------------------------------

    def _build_left(self) -> QWidget:
        box = Card(1, "Connection")
        box.setFixedWidth(280)
        lay = box.body
        lay.addWidget(set_props(QLabel("Found on this network"), role="secondary"))
        self.phone_list = mono(QListWidget())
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
        buttons = QHBoxLayout()
        self.connect_button = set_props(QPushButton("Connect"), role="primary")
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button = QPushButton("Disconnect")
        self.disconnect_button.clicked.connect(self._disconnect)
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.disconnect_button)
        lay.addLayout(buttons)
        self.state_label = set_props(QLabel(STATE_TEXT["stopped"]), role="secondary")
        self.state_label.setWordWrap(True)
        self.message_label = set_props(QLabel(), role="error")
        self.message_label.setWordWrap(True)
        lay.addWidget(self.state_label)
        lay.addWidget(self.message_label)
        lay.addStretch(0)
        wrap = QWidget()
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.addWidget(box)
        outer.addStretch(1)
        return wrap

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        self.fps_label, self.mbps_label, self.decode_label = QLabel(), QLabel(), QLabel()
        self.battery_label, self.temp_label = QLabel(), QLabel()
        self.vcam_label, self.audio_label = QLabel(), QLabel()
        for w in (self.fps_label, self.mbps_label, self.decode_label, self.battery_label,
                  self.temp_label, self.vcam_label, self.audio_label):
            bar.addWidget(w)
        self._reset_stats()

    def _reset_stats(self) -> None:
        self.fps_label.setText("-- fps")
        self.mbps_label.setText("-- Mbit/s")
        self.decode_label.setText("")
        self.battery_label.setText("Battery --")
        self.temp_label.setText("-- C")
        self.vcam_label.setText("Virtual camera: --")
        self.audio_label.setText("Mic: --")

    # -- connection -------------------------------------------------------

    def connect_to(self, address: str, code: str) -> None:
        """Fill in address and code and connect, as if typed and Connect clicked."""
        self.address_edit.setText(address)
        self.code_edit.setText(code)
        self._connect()

    def _connect(self) -> None:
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

    def _disconnect(self) -> None:
        self._connected = False
        self._pipeline.disconnect()
        self._update_buttons()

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
        self.decode_label.setText("HW decode" if s.get("hw") else "SW decode")
        if "battery" in s:
            self.battery_label.setText(f"Battery {s['battery']}%" + (" (charging)" if s.get("charging") else ""))
        if "temp_c" in s:
            self.temp_label.setText(f"{float(s['temp_c']):.1f} C")
        self.vcam_label.setText(f"Virtual camera: {s.get('vcam', '--')}")
        self.audio_label.setText(f"Mic: {s.get('audio', '--')}")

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
        if not (state == "stopped" and self._last_state in _AUTH_FAILURES):
            self.state_label.setText(STATE_TEXT.get(state, state))
        self._last_state = state
        if state in _AUTH_FAILURES:
            self._disconnect()  # the client gave up; free the decode thread and devices
        if state in ("stopped", *_AUTH_FAILURES):
            self.controls.set_hello(None)
            self.preview.clear()
            self._reset_stats()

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
        sx, sy = preview_to_stream(x, y, *self._pipeline.effective_transform())
        self._send_control({"cmd": "focus_point", "x": round(sx, 4), "y": round(sy, 4)})

    def _save_transform(self, mirror: bool, flip: bool, rotate: int) -> None:
        """The phone streams in sensor orientation: remember the user's rotation/mirroring."""
        self._settings.setValue("output/mirror", mirror)
        self._settings.setValue("output/flip", flip)
        self._settings.setValue("output/rotate", rotate)

    # -- LUT ------------------------------------------------------------

    def _choose_lut(self) -> None:
        start = str(Path(self._settings.value("output/lut_path", "", type=str)).parent)
        path, _ = QFileDialog.getOpenFileName(self, "Load LUT", start, "Cube LUTs (*.cube);;All files (*)")
        if path:
            self.load_lut(path)

    def load_lut(self, path: str) -> bool:
        """Load and apply a .cube LUT. On failure the LUT is cleared and the message says why."""
        try:
            lut = Nv12Lut(load_cube(path), Path(path).name)
        except CubeError as e:
            self._clear_lut()
            self._on_message(f"LUT not loaded: {e}")
            return False
        self._lut = lut
        self._settings.setValue("output/lut_path", str(path))
        self.controls.set_lut_name(lut.name)
        self._apply_lut()
        self._on_message(f"LUT loaded: {lut.name}", error=False)
        return True

    def _clear_lut(self) -> None:
        if self.message_label.text().startswith("LUT loaded"):
            self.message_label.clear()  # no longer true
        self._lut = None
        self._settings.remove("output/lut_path")
        self.controls.set_lut_name(None)
        self._pipeline.set_lut(None)

    def _on_lut_strength(self, pct: int) -> None:
        self._settings.setValue("output/lut_strength", pct)
        self._apply_lut()

    def _apply_lut(self) -> None:
        pct = self.controls.lut_strength_pct()
        # 0 % is an exact pass-through, so it skips the LUT (and its cost) entirely
        self._pipeline.set_lut(self._lut.tables(pct / 100) if self._lut is not None and pct > 0 else None)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._browser.stop()
        self._disconnect()
        self._settings.sync()
        super().closeEvent(event)
