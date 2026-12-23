import json
import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from phonecam.controls import ControlPanel  # noqa: E402
from phonecam.effects import Adjustments  # noqa: E402
from phonecam.pipeline import Pipeline  # noqa: E402
from phonecam import ui as ui_mod  # noqa: E402
from phonecam.ui import MainWindow, parse_address  # noqa: E402
from phonecam.vcam import VirtualCamOutput  # noqa: E402
from tools.fake_phone import FakePhone  # noqa: E402
from test_pipeline import FakeAudio, Opener  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _delete_windows():
    """Delete the windows a test leaves behind. Closed but kept, they piled up (about 70 MainWindows, 1.4 GB)
    and every theme change re-polished all of them: the later tests took minutes each, and CI timed out."""
    yield
    app = QApplication.instance()
    if app is None:
        return
    from PySide6.QtCore import QCoreApplication, QEvent

    for w in QApplication.topLevelWidgets():
        w.close()
        w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


class FakeBrowser:
    def __init__(self, on_change):
        self.on_change = on_change
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "phonecam.ini"), QSettings.Format.IniFormat)


def pump(app, cond, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return cond()


def make_window(settings, opener=None):
    browsers = []

    def factory(cb):
        browsers.append(FakeBrowser(cb))
        return browsers[-1]

    pipeline = Pipeline(vcam=VirtualCamOutput(opener=opener or Opener()), audio=FakeAudio())
    presets_dir = Path(settings.fileName()).parent / "presets"
    win = MainWindow(pipeline=pipeline, browser_factory=factory, settings=settings, presets_dir=presets_dir)
    return win, browsers[0]


def test_main_window_constructs_and_closes(qapp, settings):
    win, browser = make_window(settings)
    win.show()
    qapp.processEvents()
    assert browser.started == 1
    assert win.connect_button.isEnabled() and not win.disconnect_button.isEnabled()
    assert not win.controls.res_combo.isEnabled()  # nothing connected yet
    assert win.controls.mirror_check.isEnabled()  # local transform always available
    win.close()
    assert browser.stopped == 1


def test_mic_hint_names_the_device_to_pick(qapp, settings, monkeypatch):
    monkeypatch.setattr(ui_mod.audio, "cable_present", lambda s: True)
    monkeypatch.setattr(ui_mod.audio, "mic_name", lambda: "CABLE Output (VB-Audio Virtual Cable)")
    win, _ = make_window(settings)
    assert '"CABLE Output (VB-Audio Virtual Cable)"' in win.mic_hint.text()
    assert "Hands-Free" in win.mic_hint.text()
    assert win.mic_hint.property("role") == "secondary"
    win.close()
    monkeypatch.setattr(ui_mod.audio, "mic_name", lambda: None)  # name not found, but Pixe11 can still play
    win, _ = make_window(settings)
    assert "the VB-Cable recording device" in win.mic_hint.text()
    assert win.mic_hint.property("role") == "secondary"
    win.close()
    monkeypatch.setattr(ui_mod.audio, "cable_present", lambda s: False)
    win, _ = make_window(settings)
    assert win.mic_hint.text() == ui_mod.audio.VBCABLE_MISSING
    assert win.mic_hint.property("role") == "error"
    win.close()


def test_phone_mic_is_off_by_default_remembered_and_needs_vb_cable(qapp, settings, monkeypatch):
    win, _ = make_window(settings)
    c = win.controls
    assert not c.mic_check.isChecked()
    howto = []
    monkeypatch.setattr(win, "_show_cable_howto", lambda: howto.append(1))
    c.cable_missing.disconnect()
    c.cable_missing.connect(win._show_cable_howto)
    c.cable_check = lambda: False  # no VB-Cable: the box goes back off and the how-to opens
    c.mic_check.setChecked(True)
    assert not c.mic_check.isChecked() and howto == [1]
    assert not settings.value("audio/phone_mic", False, type=bool)
    sent = []
    c.command.connect(sent.append)
    c._hello = {"cameras": []}  # as if connected: the choice is sent to the phone
    c.cable_check = lambda: True
    c.mic_check.setChecked(True)
    assert settings.value("audio/phone_mic", False, type=bool) and sent[-1] == {"cmd": "mic", "on": True}
    c.set_phone_audio(False)
    assert "Waiting for the phone" in c.mic_check.toolTip()
    win.close()

    win2, _ = make_window(settings)  # remembered
    assert win2.controls.mic_check.isChecked()
    win2.close()


def test_voice_is_off_by_default_and_remembered(qapp, settings):
    win, _ = make_window(settings)
    c, worker = win.controls, win._pipeline._voice
    assert c.voice_combo.currentData() == "off" and c.voice_strength.value() == 80
    assert not worker._on
    c.voice_combo.setCurrentIndex(c.voice_combo.findData("noise"))
    c.voice_strength.slider.setValue(60)
    assert pump(qapp, lambda: worker._strength == 0.6, 2.0) and worker._on
    assert settings.value("audio/voice") == "noise" and settings.value("audio/voice_strength", type=int) == 60
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.voice_combo.currentData() == "noise" and win2.controls.voice_strength.value() == 60
    assert win2._pipeline._voice._on and win2._pipeline._voice._strength == 0.6
    assert win2._pipeline._voice._thread is None  # the model waits for the first sound
    win2.close()

    settings.setValue("audio/voice", "something newer")
    settings.setValue("audio/voice_strength", 400)
    win3, _ = make_window(settings)
    assert win3.controls.voice_combo.currentData() == "off" and win3.controls.voice_strength.value() == 100
    win3.close()


def test_strength_is_usable_only_with_noise_removal_and_the_mic(qapp, settings):
    win, _ = make_window(settings)
    c = win.controls
    c.cable_check = lambda: True
    assert not c.voice_combo.isEnabled() and not c.voice_strength.isEnabled()
    c.mic_check.setChecked(True)
    assert c.voice_combo.isEnabled() and not c.voice_strength.isEnabled()
    c.voice_combo.setCurrentIndex(c.voice_combo.findData("noise"))
    assert c.voice_strength.isEnabled()
    c.mic_check.setChecked(False)
    assert not c.voice_combo.isEnabled() and not c.voice_strength.isEnabled()
    win.close()


def test_voice_problem_is_shown_and_cleared(qapp, settings):
    win, _ = make_window(settings)
    hint = win.controls.voice_hint
    assert hint.isHidden()
    win._connected = True
    win._on_stats({"voice_problem": "Noise removal stopped: this PC is too slow"})
    assert not hint.isHidden() and hint.text() == "Noise removal stopped: this PC is too slow"
    assert hint.property("role") == "error"
    win._on_stats({"voice_problem": ""})
    assert hint.isHidden()
    win._on_stats({"voice_problem": "Noise removal stopped: the model failed"})
    win.controls.set_hello(None)  # disconnected
    assert hint.isHidden()
    win._connected = False
    win.close()


def test_window_streams_from_fake_phone(qapp, settings, fake_phone):
    opener = Opener()
    win, browser = make_window(settings, opener)
    win.show()
    browser.on_change([])  # discovery callback path (from a worker thread in real life)
    win.address_edit.setText(f"127.0.0.1:{fake_phone.port}")
    win.code_edit.setText(fake_phone.code)
    QTest.mouseClick(win.connect_button, Qt.MouseButton.LeftButton)
    try:
        assert pump(qapp, win.preview.has_frame, 5.0)
        assert pump(qapp, lambda: "fps" in win.fps_label.text() and "--" not in win.fps_label.text(), 3.0)
        # on a slow PC the first stats come before the first frame, so before the camera opens
        assert pump(qapp, lambda: win.vcam_label.text() == "Virtual camera: Fake Cam", 5.0), win.vcam_label.text()
        assert win.state_label.text() == "Streaming"
        # the signal path shows the real stream, and its links flow only while video does
        path = win.signal_path
        assert path.flowing and win.state_dot.property("tone") == "live"
        assert path.nodes[0].title == "Phone" and any("fps" in line for line in path.nodes[0].lines)
        assert path.nodes[2].tone == "live" and "camera in use" in path.nodes[2].lines[0]
        c = win.controls
        # fake phone's HELLO: one camera, no capabilities beyond that
        assert c.camera_combo.isEnabled() and c.camera_combo.count() == 1
        assert c.res_combo.isEnabled() and c.codec_combo.isEnabled() and c.mic_check.isEnabled()
        assert not c.mic_check.isChecked()  # the phone mic is off until the user ticks it
        c.set_phone_audio(False)  # the phone's card 02 Microphone switch is off: ticking asks it to switch on
        assert c.mic_check.isEnabled() and "tick this" in c.mic_check.toolTip()
        c.set_phone_audio(True)
        assert c.mic_check.isEnabled() and not c.mic_check.toolTip()
        for w in (c.zoom, c.torch_check, c.af_lock_check, c.ae_lock_check, c.exposure, c.wb_combo,
                  c.iso_auto, c.shutter_auto, c.focus_auto, c.stab_check):
            assert not w.isEnabled()

        # the stream widgets mirror the phone's CONFIG (720p30 at 4 Mbit/s), not the 1080p defaults
        assert pump(qapp, lambda: c.res_combo.currentIndex() == 0 and c.bitrate_spin.value() == 4, 2.0)
        assert c.fps_combo.currentData() == 30 and c.codec_combo.currentData() == "h264"

        c.bitrate_spin.setValue(10)  # a nudge starts from the real config -> one debounced command
        assert pump(qapp, lambda: any(m.get("cmd") == "stream" for m in fake_phone.controls), 2.0)
        streams = [m for m in fake_phone.controls if m.get("cmd") == "stream"]
        assert streams == [{"cmd": "stream", "width": 1280, "height": 720, "fps": 30,
                            "bitrate_kbps": 10000, "codec": "h264"}]

        c.rotate_combo.setCurrentIndex(1)  # 90 deg: output becomes portrait
        assert pump(qapp, lambda: any(cam.size == (720, 1280) for cam in opener.cams), 3.0)

        # tap on the preview: no focus/exposure capability -> nothing sent
        QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=win.preview.rect().center())
        qapp.processEvents()
        assert not any(m.get("cmd") == "focus_point" for m in fake_phone.controls)
    finally:
        win.close()
    assert browser.stopped == 1
    names = [t.name for t in threading.enumerate()]
    assert "phonecam-decode" not in names and "phonecam-client" not in names
    assert settings.value("host") == f"127.0.0.1:{fake_phone.port}"
    assert settings.value("code") == fake_phone.code


def test_settings_restore_last_host_and_code(qapp, settings):
    settings.setValue("host", "192.168.1.50")
    settings.setValue("code", "4321")
    win, _ = make_window(settings)
    try:
        assert win.address_edit.text() == "192.168.1.50"
        assert win.code_edit.text() == "4321"
    finally:
        win.close()


def test_wrong_code_shows_message_and_frees_connect(qapp, settings, fake_phone):
    win, _ = make_window(settings)
    win.address_edit.setText(f"127.0.0.1:{fake_phone.port}")
    win.code_edit.setText("9999")
    try:
        win.connect_button.click()
        assert pump(qapp, lambda: "Wrong code" in win.state_label.text(), 5.0)
        assert pump(qapp, win.connect_button.isEnabled, 1.0)
        assert "Wrong code" in win.state_label.text()
    finally:
        win.close()


@pytest.mark.parametrize("state,text", [("not_paired", "Not paired yet"),
                                        ("update_needed", "Update Pixe11 on the phone")])
def test_a_phone_that_needs_pairing_or_an_update_frees_connect(qapp, settings, state, text):
    phone = FakePhone(tls=True)  # Pixe11 0.6, and this PC is not paired with it
    phone.start()
    win, _ = make_window(settings)
    try:
        win.connect_to(f"127.0.0.1:{phone.port}", "1234")
        assert pump(qapp, lambda: win.state_label.text() == "Not paired yet", 5.0)
        assert pump(qapp, win.connect_button.isEnabled, 1.0) and phone.auths == []
        win._on_state(state)
        assert win.state_label.text() == text and ui_mod.STATE_TONE[state] == "error"
    finally:
        win.close()
        phone.stop()


def test_locked_out_phone_shows_a_distinct_message(qapp, settings, fake_phone):
    fake_phone.auth_fail = {"reason": "rate_limited", "retry_after_s": 120}
    win, _ = make_window(settings)
    try:
        win.connect_to(f"127.0.0.1:{fake_phone.port}", "9999")
        assert pump(qapp, lambda: "Too many wrong codes" in win.state_label.text(), 5.0)
        assert pump(qapp, win.connect_button.isEnabled, 1.0)
        assert "Wrong code" not in win.state_label.text()
        assert "120 s" in win.message_label.text()
        qapp.processEvents()
        assert "Too many wrong codes" in win.state_label.text()  # not overwritten by "stopped"
    finally:
        win.close()


FULL_HELLO = {
    "cameras": [
        {"id": "0", "facing": "back", "sizes": [[1280, 720, 60], [1920, 1080, 60], [3840, 2160, 30]],
         "zoom": [1.0, 8.0], "torch": True, "ois": True, "eis": False, "iso": [100, 3200],
         "shutter_ns": [100000, 500000000], "focus_min_diopters": 10.0, "ev": [-12, 12],
         "ev_step": 0.1666, "manual_wb": True},
        {"id": "1", "facing": "front", "sizes": [[1280, 720, 30]], "zoom": [1.0, 1.0], "torch": False,
         "ois": False, "eis": False, "iso": None, "shutter_ns": None, "focus_min_diopters": None,
         "ev": [-12, 12], "ev_step": 0.1666, "manual_wb": False},
    ],
    "codecs": ["h264", "hevc"],
}


def test_overlays_card_adds_orders_hides_and_remembers_layers(qapp, settings, tmp_path):
    from phonecam.overlay import Layer
    from test_overlay import write_png

    a = write_png(tmp_path / "a.png", np.full((20, 40, 4), 255, np.uint8))
    b = write_png(tmp_path / "b.png", np.full((20, 40, 4), 255, np.uint8))
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"x")
    win, _ = make_window(settings)
    o = win.controls.overlays
    assert o.layers() == [] and not o.remove_button.isEnabled()
    o.add_files([a, b])
    assert [l.path for l in o.layers()] == [a, b] and o.list.item(0).text() == "b.png"  # the top layer first
    assert len(win._overlays._entries) == 2 and win._pipeline._overlays is win._overlays
    o.size.set_silently(40)
    o.size.changed.emit(40)  # as a user drag does, debounced
    o.anchor.setCurrentIndex(0)
    assert o.layers()[1] == Layer(b, anchor=0, size=40)
    o.down_button.click()  # b goes below a
    assert [l.path for l in o.layers()] == [b, a]
    o.list.item(1).setCheckState(Qt.CheckState.Unchecked)  # hide b (now listed second)
    assert not o.layers()[0].visible and [e.layer.path for e in win._overlays._entries] == [a]
    o.add_files([str(bad)])
    assert o.error.text() and "bad.png" in o.error.text()
    win.close()

    win2, _ = make_window(settings)  # remembered
    o2 = win2.controls.overlays
    assert [l.path for l in o2.layers()] == [b, a, str(bad)] and not o2.layers()[0].visible
    assert o2.layers()[0].size == 40 and o2.list.currentRow() == 0
    o2.remove_button.click()  # the selected (top) layer: bad.png
    assert [l.path for l in o2.layers()] == [b, a] and not o2.error.text()
    win2.close()


def test_overlay_layer_settings_drag_and_presets(qapp, settings, tmp_path, monkeypatch):
    from phonecam.overlay import Layer
    from test_overlay import write_png

    a = write_png(tmp_path / "a.png", np.full((20, 40, 4), 255, np.uint8))
    win, _ = make_window(settings)
    o = win.controls.overlays
    o.add_files([a])
    assert not o.speed.isEnabled() and not o.once.isEnabled() and not o.tolerance.isEnabled()  # a still picture
    o.rotation.changed.emit(30)
    o.key.setCurrentIndex(1)
    assert o.tolerance.isEnabled()
    o.under.setChecked(True)
    assert o.layers()[0] == Layer(a, rotation=30, key=1, under=True)
    assert win._overlays.has_under()
    o.add_files([str(tmp_path / "clip.mp4")])  # an animated file (missing, so only listed as an error)
    assert o.speed.isEnabled() and o.once.isEnabled()
    o.list.setCurrentRow(1)  # back to a.png

    # dragging on the preview moves the layer from its anchor; it is saved once, when the drag ends
    win._connected = True
    win._overlays.rects = {0: (0.7, 0.7, 0.2, 0.1)}
    assert win.preview.can_drag(0.8, 0.75) and not win.preview.can_drag(0.1, 0.1)
    win.preview.drag_started.emit(0.8, 0.75)
    win.preview.dragged.emit(0.7, 0.7)
    assert (o.layers()[0].dx, o.layers()[0].dy) == (-100, -50)
    assert '"dx": -100' not in settings.value("overlays/layers", "", type=str)
    win.preview.drag_finished.emit()
    assert '"dx": -100' in settings.value("overlays/layers", "", type=str)
    o.anchor.setCurrentIndex(0)  # picking a position resets the drag
    assert (o.layers()[0].dx, o.layers()[0].dy) == (0, 0)

    # a preset saves the layers and brings them back; one without layers leaves them alone
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "With logo")
    win.controls.preset_save_as.emit()
    assert win.presets.get("With logo").overlays == tuple(o.layers())
    saved = o.layers()
    o.set_layers([])
    win._on_overlays_changed([])
    _pick(win, "Kodak Gold 200")
    assert o.layers() == []
    _pick(win, "With logo")
    assert o.layers() == saved and len(win._overlays._entries) == 1
    _pick(win, "Kodak Gold 200")
    assert o.layers() == saved
    win.close()


def test_the_overlay_error_label_is_plain_text(qapp):
    _box, panel = _overlay_panel()  # keep the box: it owns the widgets
    assert panel.error.textFormat() == Qt.TextFormat.PlainText


@pytest.mark.parametrize("path", ['C:\\a & b\\<img src="x">.png', "C:\\Me & you\\logo  (2) [final] &amp;.png"])
def test_the_overlay_tooltip_shows_the_path_as_written(qapp, path):
    from PySide6.QtGui import QTextDocument, Qt as GuiQt
    from phonecam.overlay import Layer

    _form, panel = _overlay_panel()
    panel.set_layers([Layer(path)])
    tip = panel.list.item(0).toolTip()
    assert GuiQt.mightBeRichText(tip)  # Qt draws it as rich text, so the escapes are never shown
    doc = QTextDocument()
    doc.setHtml(tip)
    assert doc.toPlainText() == path


def _overlay_panel():
    from PySide6.QtWidgets import QFormLayout, QWidget
    from phonecam.overlay_panel import OverlayPanel

    box = QWidget()
    return box, OverlayPanel(QFormLayout(box), parent=box)


def test_focus_peaking_while_the_focus_slider_moves(qapp, settings):
    win, _ = make_window(settings)
    assert win._pipeline._peaking is None
    win.controls.focus.slider.actionTriggered.emit(1)
    assert win._pipeline._peaking is not None and win._peaking_off.isActive()
    win._peaking_off.timeout.emit()
    assert win._pipeline._peaking is None
    win.close()


def test_focus_distance_in_words():
    from phonecam.controls import focus_label

    assert [focus_label(d) for d in (None, 0, 10, 2, 1, 1 / 1.5, 0.05)] == \
        ["Auto", "∞", "10 cm", "50 cm", "1 m", "1.5 m", "20 m"]  # as on the phone (FocusTest.kt)


def test_control_panel_mirrors_the_phones_focus_without_sending(qapp, monkeypatch):
    from phonecam import controls as controls_mod

    panel = ControlPanel()
    sent = []
    panel.command.connect(sent.append)
    panel.set_hello(FULL_HELLO)  # camera 0: focus down to 10 diopters (10 cm)
    panel.show_phone_focus(5.0)  # the phone's own Focus card set 20 cm
    assert not panel.focus_auto.isChecked() and panel.focus.isEnabled()
    assert panel.focus.value() == 5.0 and panel.focus.label.text() == "20 cm" and sent == []
    panel.show_phone_focus(None)  # back to autofocus on the phone
    assert panel.focus_auto.isChecked() and sent == []
    # a change made here wins for 2 s: the phone has not echoed it yet
    panel.focus_auto.setChecked(False)
    assert sent[-1]["cmd"] == "focus_distance"
    panel.show_phone_focus(None)
    assert not panel.focus_auto.isChecked()
    monkeypatch.setattr(controls_mod.time, "monotonic", lambda: 1e12)
    panel.show_phone_focus(None)
    assert panel.focus_auto.isChecked()
    panel.set_hello({"cameras": [dict(FULL_HELLO["cameras"][1])], "codecs": ["h264"]})  # fixed focus: ignored
    panel.show_phone_focus(3.0)
    assert panel.focus_auto.isChecked()


def test_control_panel_gates_and_sends_commands(qapp):
    panel = ControlPanel()
    sent = []
    panel.command.connect(sent.append)
    panel.set_hello(FULL_HELLO)
    for w in (panel.zoom, panel.torch_check, panel.af_lock_check, panel.ae_lock_check, panel.exposure,
              panel.wb_combo, panel.iso_auto, panel.shutter_auto, panel.focus_auto, panel.stab_check):
        assert w.isEnabled(), w
    assert not panel.iso.isEnabled()  # Auto is checked
    assert sent == []  # populating sends nothing

    panel.torch_check.setChecked(True)
    panel.iso_auto.setChecked(False)
    assert panel.iso.isEnabled()
    panel.wb_combo.setCurrentIndex(panel.wb_combo.findData("manual"))
    assert panel.kelvin.isEnabled()
    panel.focus_auto.setChecked(False)
    panel.focus_auto.setChecked(True)
    assert {"cmd": "torch", "on": True} in sent
    assert {"cmd": "iso", "value": 100} in sent
    assert {"cmd": "wb", "mode": "manual", "kelvin": 5500} in sent
    assert {"cmd": "focus_distance", "diopters": 0.0} in sent
    assert sent[-1] == {"cmd": "focus_distance", "diopters": None}

    # slider: debounced, one command after the moves stop
    sent.clear()
    for pos in (150, 200, 250):
        panel.zoom.slider.setValue(pos)
    assert sent == []
    assert pump(qapp, lambda: sent, 1.0)
    QTest.qWait(300)
    assert sent == [{"cmd": "zoom", "ratio": 2.5}]

    # 2160p supports 30 fps only on this camera
    panel.res_combo.setCurrentIndex(2)
    assert not panel.fps_combo.model().item(1).isEnabled()

    # front camera: fewer capabilities
    sent.clear()
    panel.camera_combo.setCurrentIndex(1)
    assert sent[0] == {"cmd": "switch_camera", "id": "1"}
    assert not panel.zoom.isEnabled() and not panel.torch_check.isEnabled()
    assert not panel.iso_auto.isEnabled() and not panel.focus_auto.isEnabled()
    assert panel.exposure.isEnabled() and panel.focus_point_enabled()
    assert panel.wb_combo.findData("manual") == -1
    assert not panel.res_combo.model().item(1).isEnabled()  # 1080p not offered

    panel.set_hello(None)
    assert not panel.res_combo.isEnabled() and not panel.camera_combo.isEnabled()
    assert not panel.focus_point_enabled()


def test_preview_click_sends_focus_point_in_stream_coordinates(qapp, settings):
    win, _ = make_window(settings)
    sent = []
    win._pipeline.send_control = lambda cmd: sent.append(cmd) or True
    try:
        win.resize(1200, 700)
        win.show()
        win.controls.set_hello(FULL_HELLO)
        win._connected = True
        win.preview.set_frame(np.zeros((540, 960, 3), np.uint8))
        win.controls.mirror_check.setChecked(True)
        qapp.processEvents()
        rect = win.preview._image_rect()
        pos = QPointF(rect.x() + rect.width() * 0.25, rect.y() + rect.height() * 0.5).toPoint()
        QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=pos)
        assert len(sent) == 1 and sent[0]["cmd"] == "focus_point"
        assert sent[0]["x"] == pytest.approx(0.75, abs=0.01)  # mirrored back to stream coords
        assert sent[0]["y"] == pytest.approx(0.5, abs=0.01)
    finally:
        win.close()


@pytest.mark.parametrize("text,expected", [
    ("192.168.1.5", ("192.168.1.5", 4747)),
    (" 10.0.0.2:5000 ", ("10.0.0.2", 5000)),
    ("phone.local:4747", ("phone.local", 4747)),
    ("", None),
    ("1.2.3.4:abc", None),
    ("1.2.3.4:70000", None),
])
def test_parse_address(text, expected):
    assert parse_address(text) == expected


def test_output_transform_is_remembered(qapp, settings):
    win, _ = make_window(settings)
    try:
        assert win.controls.transform() == (False, False, 0)  # first run: identity
        win.controls.mirror_check.setChecked(True)
        win.controls.rotate_combo.setCurrentIndex(win.controls.rotate_combo.findData(270))
    finally:
        win.close()
    assert settings.value("output/mirror", type=bool) is True
    assert settings.value("output/rotate", type=int) == 270

    win, _ = make_window(settings)
    try:
        assert win.controls.transform() == (True, False, 270)
        assert win._pipeline._transform == (True, False, 270)  # applied to the output, not just the widgets
    finally:
        win.close()


def test_restore_ignores_bad_rotation_values(qapp, settings):
    settings.setValue("output/rotate", 45)
    settings.setValue("output/flip", True)
    win, _ = make_window(settings)
    try:
        assert win.controls.transform() == (False, True, 0)
    finally:
        win.close()


CODEC_SIZES_HELLO = {
    "cameras": [
        {"id": "0", "facing": "back", "sizes": [[1280, 720, 30], [1920, 1080, 30], [3840, 2160, 30]],
         "codec_sizes": {"h264": [[1280, 720, 30], [1920, 1080, 30]],
                         "hevc": [[1280, 720, 30], [1920, 1080, 30], [3840, 2160, 30]]},
         "zoom": [1.0, 8.0], "torch": True, "ois": False, "eis": False, "iso": None, "shutter_ns": None,
         "focus_min_diopters": None, "ev": [-12, 12], "ev_step": 0.1666, "manual_wb": False},
        {"id": "1", "facing": "front", "sizes": [[1280, 720, 30], [1920, 1080, 30]],
         "codec_sizes": {"h264": [[1280, 720, 30], [1920, 1080, 30]],
                         "hevc": [[1280, 720, 30], [1920, 1080, 30]]},
         "zoom": [1.0, 1.0], "torch": False, "ois": False, "eis": False, "iso": None, "shutter_ns": None,
         "focus_min_diopters": None, "ev": [-12, 12], "ev_step": 0.1666, "manual_wb": False},
    ],
    "codecs": ["h264", "hevc"],
}


def test_config_is_mirrored_without_sending_commands(qapp):
    panel = ControlPanel()
    sent = []
    panel.command.connect(sent.append)
    panel.set_config({"codec": "hevc", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 35000})
    assert panel.res_combo.currentIndex() == 1  # disconnected: ignored, defaults stay
    panel.set_hello(FULL_HELLO)
    assert (panel.res_combo.currentIndex(), panel.bitrate_spin.value()) == (1, 16)  # HELLO alone: defaults

    # what the phone kept across a reconnect: 2160p30 HEVC at 35 Mbit/s
    panel.set_config({"codec": "hevc", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 35000,
                      "camera": "0"})
    assert panel.res_combo.currentIndex() == 2 and panel.fps_combo.currentData() == 30
    assert panel.codec_combo.currentData() == "hevc" and panel.bitrate_spin.value() == 35
    assert not panel.fps_combo.model().item(1).isEnabled()  # re-gated for 2160p: 30 fps only
    QTest.qWait(250)
    assert sent == []  # mirroring never sends anything

    panel.bitrate_spin.setValue(36)  # the next tweak starts from the real config
    assert pump(qapp, lambda: sent, 1.0)
    assert sent == [{"cmd": "stream", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 36000,
                     "codec": "hevc"}]

    # a CONFIG arriving while a user change is still debounced does not overwrite it
    sent.clear()
    panel.bitrate_spin.setValue(20)
    panel.set_config({"codec": "hevc", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 36000})
    assert panel.bitrate_spin.value() == 20
    assert pump(qapp, lambda: sent, 1.0)
    assert sent[-1]["bitrate_kbps"] == 20000

    # a rejected switch_camera: CONFIG names the camera really streaming, the combo follows it
    sent.clear()
    panel.camera_combo.setCurrentIndex(1)
    assert sent == [{"cmd": "switch_camera", "id": "1"}] and not panel.zoom.isEnabled()
    panel.set_config({"codec": "h264", "width": 1920, "height": 1080, "fps": 30, "bitrate_kbps": 16000,
                      "camera": "0"})
    assert panel.camera_combo.currentIndex() == 0 and panel.zoom.isEnabled()
    assert panel.res_combo.currentIndex() == 1 and panel.codec_combo.currentData() == "h264"
    QTest.qWait(250)
    assert sent == [{"cmd": "switch_camera", "id": "1"}]  # nothing more was sent

    # a CONFIG without "camera" (older phone build) leaves the camera combo alone
    panel.set_config({"codec": "h264", "width": 1280, "height": 720, "fps": 60, "bitrate_kbps": 8000})
    assert panel.camera_combo.currentIndex() == 0
    assert (panel.res_combo.currentIndex(), panel.fps_combo.currentData(), panel.bitrate_spin.value()) == (0, 60, 8)


def test_resolution_only_one_codec_can_do_switches_codec(qapp):
    panel = ControlPanel()
    sent = []
    panel.command.connect(sent.append)
    panel.set_hello(CODEC_SIZES_HELLO)
    item = panel.codec_combo.model().item
    assert panel.res_combo.model().item(2).isEnabled()  # 2160p offered (by HEVC)
    assert panel.codec_combo.currentData() == "h264" and item(0).isEnabled() and item(1).isEnabled()

    panel.res_combo.setCurrentIndex(2)  # 2160p: H.264 cannot, so HEVC is picked and H.264 greyed out
    assert panel.codec_combo.currentData() == "hevc"
    assert not item(0).isEnabled() and item(1).isEnabled()
    assert pump(qapp, lambda: sent, 1.0)
    QTest.qWait(250)
    assert sent == [{"cmd": "stream", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 16000,
                     "codec": "hevc"}]  # one debounced command with both changes

    panel.res_combo.setCurrentIndex(1)  # 1080p: H.264 available again, HEVC kept
    assert item(0).isEnabled() and panel.codec_combo.currentData() == "hevc"

    # a HELLO without codec_sizes (older phone build): every advertised codec stays selectable
    panel.set_hello(FULL_HELLO)
    panel.res_combo.setCurrentIndex(2)
    assert item(0).isEnabled() and panel.codec_combo.currentData() == "h264"


def test_command_line_options():
    from phonecam.__main__ import parse_args

    args, rest = parse_args(["--connect", "192.168.1.5:4747", "--code", "1234", "-platform", "offscreen"])
    assert (args.connect, args.code, args.settings, args.log) == ("192.168.1.5:4747", "1234", None, None)
    assert rest == ["-platform", "offscreen"]  # left for Qt


def test_connect_to_streams_from_fake_phone(qapp, settings, fake_phone):
    win, _ = make_window(settings)
    try:
        win.connect_to(f"127.0.0.1:{fake_phone.port}", fake_phone.code)
        assert pump(qapp, lambda: win.state_label.text() == "Streaming", 5.0)
    finally:
        win.close()


class FakeUsb:
    def __init__(self, on_change, port=None):
        self.on_change, self.port, self.enabled, self.stopped = on_change, port, None, 0

    def start(self):
        pass

    def set_enabled(self, enabled):
        self.enabled = enabled

    def poll_now(self):
        pass

    def port_for(self, serial):
        return self.port if serial == "s1" else None

    def ensure_forward(self, serial):
        return self.port_for(serial)

    def stop(self):
        self.stopped += 1


def test_usb_phones_are_listed_and_connect_through_the_forward(qapp, settings, fake_phone):
    from phonecam.usb import UsbPhone

    usbs = []
    pipeline = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    win = MainWindow(pipeline=pipeline, browser_factory=FakeBrowser, settings=settings,
                     presets_dir=Path(settings.fileName()).parent / "presets",
                     usb_factory=lambda cb: usbs.append(FakeUsb(cb, fake_phone.port)) or usbs[-1])
    watcher = usbs[0]
    try:
        assert watcher.enabled is True  # the phone page, nothing connected
        watcher.on_change([UsbPhone("s1", "Redmi Note 8 Pro", "device", fake_phone.port),
                           UsbPhone("s2", "s2", "unauthorized", None)])
        assert pump(qapp, lambda: win.phone_list.count() == 1, 2.0)
        assert win.phone_list.item(0).text().startswith("Redmi Note 8 Pro (USB)")
        assert "Allow" in win.usb_hint.text() and not win.usb_hint.isHidden()
        win._on_phone_clicked(win.phone_list.item(0))
        assert win.address_edit.text() == "usb:s1"
        win.code_edit.setText(fake_phone.code)
        win._connect()
        assert pump(qapp, lambda: win.state_label.text() == "Streaming", 5.0)
        assert watcher.enabled is True  # still watched, so a replug restores the forward
        win._disconnect()
        win.connect_to("usb:gone", fake_phone.code)  # not on the cable: a message, no connection
        assert "USB" in win.message_label.text() and win.connect_button.isEnabled()
    finally:
        win.close()
    assert watcher.stopped == 1


class FakeTether:
    def __init__(self, on_change):
        self.on_change, self.enabled, self.probe, self.polls, self.stopped = on_change, None, None, 0, 0

    def start(self):
        pass

    def set_enabled(self, enabled, probe=True):
        self.enabled, self.probe = enabled, probe

    def poll_now(self):
        self.polls += 1

    def stop(self):
        self.stopped += 1


def test_tethered_phone_is_listed_connects_and_the_internet_warning_clears(qapp, settings, fake_phone, monkeypatch):
    from phonecam import tether, ui
    from phonecam.discovery import FoundPhone
    from phonecam.tether import TetheredPhone, TetherState

    monkeypatch.setattr(ui, "DEFAULT_PORT", fake_phone.port)
    answers, asked, tethers = [False, True], [], []
    monkeypatch.setattr(tether, "prefer_other_internet", lambda index: asked.append(index) or answers.pop(0))
    win = MainWindow(pipeline=Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio()),
                     browser_factory=FakeBrowser, settings=settings,
                     presets_dir=Path(settings.fileName()).parent / "presets",
                     tether_factory=lambda cb: tethers.append(FakeTether(cb)) or tethers[-1])
    watcher = tethers[0]
    try:
        assert watcher.enabled is True and watcher.probe is True
        win._on_phones([FoundPhone("Redmi", "127.0.0.1", fake_phone.port), FoundPhone("Galaxy", "10.0.0.9", 4747)])
        watcher.on_change(TetherState((TetheredPhone("127.0.0.1", 23, False),)))
        assert pump(qapp, lambda: "press Start" in win.usb_hint.text(), 2.0)
        assert win.phone_list.count() == 2 and win.internet_button.isHidden()

        watcher.on_change(TetherState((TetheredPhone("127.0.0.1", 23, True),), 23))
        assert pump(qapp, lambda: not win.internet_button.isHidden(), 2.0)
        assert win.usb_hint.isHidden() and not win.internet_hint.isHidden()
        assert win.phone_list.count() == 2  # the same phone found by mDNS is not listed twice
        assert win.phone_list.item(0).text().startswith("Phone (USB tethering)")

        win._on_phone_clicked(win.phone_list.item(0))
        win.code_edit.setText(fake_phone.code)
        win._connect()
        assert pump(qapp, lambda: win.state_label.text() == "Streaming", 5.0)
        assert watcher.enabled is True and watcher.probe is False
        assert win.signal_path.links[0] == "usb · tcp"

        win.internet_button.click()  # "No" in the UAC prompt
        assert pump(qapp, lambda: watcher.polls == 1, 2.0)
        assert "permission" in win.message_label.text() and win.internet_button.isEnabled()
        win.internet_button.click()
        assert pump(qapp, lambda: watcher.polls == 2, 2.0)
        assert asked == [23, 23] and not win.internet_button.isHidden()  # until a poll sees the new route
        watcher.on_change(TetherState((TetheredPhone("127.0.0.1", 23, True),)))
        assert pump(qapp, lambda: win.internet_button.isHidden() and win.internet_hint.isHidden(), 2.0)
    finally:
        win.close()
    assert watcher.stopped == 1


def test_auto_rotate_defaults_on_and_is_remembered(qapp, settings):
    win, _ = make_window(settings)
    try:
        assert win.controls.auto_rotate_check.isChecked()  # first run: on
        assert win._pipeline._auto_rotate is True
        win.controls.auto_rotate_check.setChecked(False)
        assert win._pipeline._auto_rotate is False
    finally:
        win.close()
    assert settings.value("output/auto_rotate", type=bool) is False

    win, _ = make_window(settings)
    try:
        assert not win.controls.auto_rotate_check.isChecked()
        assert win._pipeline._auto_rotate is False  # applied to the output, not just the widget
    finally:
        win.close()


def test_preview_click_uses_the_phone_rotation(qapp, settings):
    win, _ = make_window(settings)
    sent = []
    win._pipeline.send_control = lambda cmd: sent.append(cmd) or True
    try:
        win.resize(1200, 700)
        win.show()
        win.controls.set_hello(FULL_HELLO)
        win._connected = True
        win._pipeline.on_status({"rotation": 90})  # phone held portrait: output turned 90 deg
        win.preview.set_frame(np.zeros((960, 540, 3), np.uint8))
        qapp.processEvents()
        rect = win.preview._image_rect()
        # top-left quarter of the upright image = bottom-left of the sideways stream
        pos = QPointF(rect.x() + rect.width() * 0.25, rect.y() + rect.height() * 0.1).toPoint()
        QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=pos)
        assert len(sent) == 1
        assert sent[0]["x"] == pytest.approx(0.1, abs=0.02)
        assert sent[0]["y"] == pytest.approx(0.75, abs=0.02)

        win.controls.auto_rotate_check.setChecked(False)  # manual only: no rotation
        QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=pos)
        assert sent[1]["x"] == pytest.approx(0.25, abs=0.02)
        assert sent[1]["y"] == pytest.approx(0.1, abs=0.02)
    finally:
        win.close()


def test_lut_load_strength_clear_and_restore(qapp, settings, tmp_path):
    from tests.test_lut import INVERT, cube_text

    good = tmp_path / "invert.cube"
    good.write_text(cube_text(2, INVERT))
    bad = tmp_path / "bad.cube"
    bad.write_text("LUT_1D_SIZE 2\n0 0 0\n1 1 1\n")
    win, _ = make_window(settings)
    on = lambda: _wait(qapp, lambda: not win._colour_busy and win._pipeline._colour is not None)  # noqa: E731
    try:
        assert win._pipeline._colour is None
        assert not win.controls.lut_clear_button.isEnabled()
        assert win.load_lut(str(good))
        assert win.controls.lut_name_label.text() == "invert.cube"
        assert on()
        win.controls.set_lut_strength_pct(0)
        win._on_lut_strength(0)  # 0 % = exact pass-through: no colour work at all
        assert _wait(qapp, lambda: not win._colour_busy) and win._pipeline._colour is None
        win.controls.set_lut_strength_pct(60)
        win._on_lut_strength(60)
        assert on()
        assert not win.load_lut(str(bad))  # a bad file clears the LUT and says why
        assert "1D LUT" in win.message_label.text()
        assert _wait(qapp, lambda: not win._colour_busy) and win._pipeline._colour is None
        assert win.load_lut(str(good))
        assert on()
    finally:
        win.close()
    assert settings.value("output/lut_strength", type=int) == 60

    win, _ = make_window(settings)  # restored on start
    try:
        assert win.controls.lut_strength_pct() == 60
        assert _wait(qapp, lambda: win._pipeline._colour is not None)
        win.controls.lut_clear_button.click()
        assert _wait(qapp, lambda: not win._colour_busy) and win._pipeline._colour is None
    finally:
        win.close()
    assert not settings.value("output/lut_path", "")

    settings.setValue("output/lut_path", str(tmp_path / "gone.cube"))
    win, _ = make_window(settings)  # a missing file on start clears it with a message
    try:
        assert win._pipeline._colour is None
        assert "LUT not loaded" in win.message_label.text()
    finally:
        win.close()
    assert not settings.value("output/lut_path", "")


def test_signals_queued_before_disconnect_are_ignored(qapp, settings):
    win, _ = make_window(settings)
    try:
        assert not win._connected
        win._on_stats({"fps": 29.9, "mbps": 8.0, "hw": True, "vcam": "x", "audio": "y"})
        win._on_hello({"cameras": [{"id": "0", "facing": "back", "sizes": [[1920, 1080, 30]]}],
                       "codecs": ["h264"]})
        assert win.fps_label.text() == "-- fps"  # stale stats not shown
        assert not win.controls.res_combo.isEnabled()  # stale HELLO did not re-enable the controls
    finally:
        win.close()


def test_clearing_the_lut_removes_the_loaded_message(qapp, settings, tmp_path):
    from tests.test_lut import INVERT, cube_text

    good = tmp_path / "invert.cube"
    good.write_text(cube_text(2, INVERT))
    win, _ = make_window(settings)
    try:
        assert win.load_lut(str(good))
        assert win.message_label.text() == "LUT loaded: invert.cube"
        win.controls.lut_clear_button.click()
        assert win.message_label.text() == ""
        win._on_message("Virtual camera unavailable: x")  # other messages are left alone
        win._clear_lut()
        assert win.message_label.text() == "Virtual camera unavailable: x"
    finally:
        win.close()


def test_image_source_and_vcam_switch(qapp, settings, tmp_path):
    from test_pipeline import write_png

    img = tmp_path / "away.png"
    write_png(img, np.full((360, 640, 3), 200, np.uint8))
    opener = Opener()
    win, _ = make_window(settings, opener=opener)
    try:
        assert win.connect_button.text() == "Connect"
        win.source_seg.setCurrentIndex(win.source_seg.findData("image"))
        assert (win.connect_button.text(), win.disconnect_button.text()) == ("Start", "Stop")
        win._connect()
        assert win.message_label.text() == "Choose a picture or video first."
        win.set_image(str(img))
        assert win.image_label.text() == "away.png"
        win._connect()
        assert pump(qapp, lambda: opener.frame_count() >= 3 and win.state_label.text() == "Streaming", 5)
        assert pump(qapp, lambda: win.decode_label.text() == "Image", 3)
        assert win.vcam_button.text() == "Stop virtual camera"
        win.vcam_button.click()
        assert win.vcam_button.text() == "Start virtual camera"
        assert pump(qapp, lambda: win.vcam_label.text() == "Virtual camera: off", 3)
        n = opener.frame_count()
        assert pump(qapp, lambda: win.preview.has_frame(), 2)  # preview keeps running
        assert opener.frame_count() <= n + 1
        win.disconnect_button.click()
        assert win.state_label.text() == "Disconnected" or pump(qapp, lambda: win.state_label.text() == "Disconnected", 2)
    finally:
        win.close()
    assert settings.value("source/mode") == "image"
    assert settings.value("vcam/enabled", type=bool) is False

    win, _ = make_window(settings)  # remembered
    try:
        assert win.source_mode() == "image" and win.vcam_button.text() == "Start virtual camera"
        assert not win._pipeline.vcam_enabled
    finally:
        win.close()


def test_looks_card_selects_in_background_and_is_remembered(qapp, settings):
    win, _ = make_window(settings)
    try:
        assert win.controls.look_key() == "" and win._pipeline._look is None
        assert len(win.controls.look_buttons) == 12  # None + 11 looks
        win.controls.look_buttons["cinestill800t"].click()
        assert "Preparing CineStill 800T" in win.controls.look_note.text()
        assert pump(qapp, lambda: win._pipeline._look is not None and not win._film_busy, 10)
        assert win._pipeline._look.name == "CineStill 800T"
        assert pump(qapp, lambda: win._pipeline._colour is not None and not win._colour_busy, 10)
        assert win.controls.look_note.text().startswith("Tungsten teal")
        win.controls.set_look_strength_pct(0)
        win._on_look_strength(0)  # 0 % = off, no processing at all
        assert pump(qapp, lambda: not win._film_busy, 10) and win._pipeline._look is None
        assert pump(qapp, lambda: not win._colour_busy, 10) and win._pipeline._colour is None
        win.controls.set_look_strength_pct(60)
        win._on_look_strength(60)
        from phonecam.looks import LOOKS_BY_KEY

        full = LOOKS_BY_KEY["cinestill800t"].effects.grain
        assert pump(qapp, lambda: win._pipeline._look is not None and not win._film_busy
                    and abs(win._pipeline._look.look.effects.grain - 0.6 * full) < 1e-9, 10)
    finally:
        win.close()
    win, _ = make_window(settings)
    try:
        assert win.controls.look_key() == "cinestill800t" and win.controls.look_strength_pct() == 60
        assert pump(qapp, lambda: win._pipeline._look is not None, 10)
        win.controls.look_buttons[""].click()
        assert pump(qapp, lambda: not win._film_busy, 10) and win._pipeline._look is None
    finally:
        win.close()
    assert settings.value("look/key") == ""


def test_look_button_shows_the_ampersand(qapp):
    from phonecam.controls import ControlPanel

    panel = ControlPanel()
    assert panel.look_buttons["bw"].text() == "Black && White Film"  # displays as "Black & White Film"


def test_card_titles_keep_their_height_when_the_window_is_a_little_too_short(qapp, settings):
    """Cards that almost fit must scroll: the titles were squeezed to 8 px, showing only a strip of their icons."""
    win, _ = make_window(settings)
    for card in win.cards():
        card.set_expanded(card.key in ("stream", "camera_output"), animate=False)
    win.show()
    qapp.processEvents()
    panel, view = win.controls, win._controls_scroll.viewport()
    chrome = win.height() - view.height()
    for missing in (1, 20, 60):
        win.resize(win.width(), panel.sizeHint().height() + chrome - missing)
        qapp.processEvents()
        assert view.height() < panel.sizeHint().height()
        for card in win.cards():
            assert card.tab.height() >= card.tab.sizeHint().height(), (missing, card.key)
    win.close()


@pytest.mark.parametrize("open_at_start", [(), ("stream",), ("stream", "overlays")])
def test_cards_closed_at_start_are_not_cut_off_when_opened(qapp, settings, tmp_path, open_at_start):
    """The panel's width was measured from the open cards only, so a card opened later was cut at the right edge."""
    from test_overlay import write_png

    for key in ("stream", "camera_output", "looks_lut", "effects", "overlays"):
        settings.setValue(f"cards/{key}", key in open_at_start)
    win, _ = make_window(settings)
    win.show()
    qapp.processEvents()
    panel_cards = [card for card in win.cards() if win.controls.isAncestorOf(card)]
    assert [c.key for c in panel_cards if c.is_expanded()] == list(open_at_start)
    view = win._controls_scroll.viewport()
    for card in panel_cards:
        card.set_expanded(True, animate=False)
        qapp.processEvents()
        assert win.controls.width() <= view.width(), card.key
    win.controls.overlays.add_files([write_png(tmp_path / "a.png", np.full((20, 40, 4), 255, np.uint8))])
    qapp.processEvents()
    assert win.controls.width() <= view.width()
    win.close()


def test_cards_are_numbered_collapsible_and_remembered(qapp, settings):
    win, _ = make_window(settings)
    cards = win.cards()
    assert [c.index for c in cards] == list(range(1, 8))
    assert [c.title for c in cards] == ["Source", "Virtual camera", "Stream", "Camera & output", "Looks & LUT",
                                        "Effects", "Overlays"]
    assert cards[3].tab.text().startswith("04  Camera && output")  # displays as "Camera & output"
    assert all(c.is_expanded() for c in cards)  # default open
    cards[3].tab.click()
    cards[4].tab.click()
    assert settings.value("cards/camera_output", type=bool) is False
    win.close()

    win2, _ = make_window(settings)
    states = {c.key: c.is_expanded() for c in win2.cards()}
    assert states["camera_output"] is False and states["looks_lut"] is False
    assert sum(states.values()) == 5
    win2.cards()[3].tab.click()
    assert settings.value("cards/camera_output", type=bool) is True
    win2.close()


def test_output_quality_and_gpu_switch_are_remembered(qapp, settings):
    from phonecam import gpu

    win, _ = make_window(settings)
    assert win.quality_seg.currentData() == 0 and win._pipeline._max_h is None  # default: the source size
    win.quality_seg.setCurrentIndex(win.quality_seg.findData(720))
    assert win._pipeline._max_h == 720 and settings.value("output/max_height", type=int) == 720
    win.set_gpu_enabled(False)
    assert not gpu.available() and settings.value("output/gpu", type=bool) is False
    assert win.aspect_combo.currentText() == "Full frame" and win._pipeline._aspect is None
    win.aspect_combo.setCurrentIndex(win.aspect_combo.findText("4:3"))
    assert abs(win._pipeline._aspect - 4 / 3) < 1e-6
    win.close()

    win2, _ = make_window(settings)
    assert win2.quality_seg.currentData() == 720 and win2._pipeline._max_h == 720
    assert win2.aspect_combo.currentText() == "4:3" and abs(win2._pipeline._aspect - 4 / 3) < 1e-6
    assert not gpu._enabled
    win2.set_gpu_enabled(True)
    assert gpu._enabled
    win2.close()


def _wait(qapp, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    return cond()


def test_effects_sliders_bake_apply_and_are_remembered(qapp, settings):
    from phonecam.effects import Adjustments

    win, _ = make_window(settings)
    assert win._pipeline._colour is None  # all sliders at 0: no stage at all
    win.controls.effect_sliders["exposure"].slider.setValue(50)  # ticks of 0.01 stops
    win.controls.effect_sliders["saturation"].slider.setValue(-30)
    assert _wait(qapp, lambda: win._pipeline._colour is not None)
    assert settings.value("effects/exposure", type=float) == 0.5
    assert settings.value("effects/saturation", type=float) == -30
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.effects() == Adjustments(exposure=0.5, saturation=-30)
    assert _wait(qapp, lambda: win2._pipeline._colour is not None)
    win2.controls.effects_reset_button.click()
    assert _wait(qapp, lambda: not win2._colour_busy) and win2._pipeline._colour is None
    assert win2.controls.effects().is_identity
    assert settings.value("effects/exposure", type=float) == 0
    win2.close()


def test_effects_latest_request_wins(qapp, settings):
    from phonecam.effects import Adjustments

    win, _ = make_window(settings)
    for v in (0.1, 0.2, 0.3, 0.4):
        win.apply_effects(Adjustments(exposure=v))
    assert _wait(qapp, lambda: not win._colour_busy and not win._colour_pending)
    assert settings.value("effects/exposure", type=float) == 0.4
    win.apply_effects(Adjustments(contrast=20))
    win.apply_effects(Adjustments())  # back to zero while a bake runs: stays off when it lands
    assert _wait(qapp, lambda: not win._colour_busy)
    assert win._pipeline._colour is None
    win.close()


def test_effects_double_click_resets_one_slider(qapp, settings):
    win, _ = make_window(settings)
    seen = []
    win.controls.effects_changed.connect(seen.append)
    row = win.controls.effect_sliders["contrast"]
    row.slider.setValue(40)
    QTest.mouseDClick(row.slider, Qt.MouseButton.LeftButton)
    assert row.value() == 0 and seen and seen[-1].contrast == 0
    win.close()


def test_effects_heat_section_shows_settings_only_while_on(qapp, settings):
    from phonecam.effects import Adjustments

    win, _ = make_window(settings)
    c = win.controls
    hs = c.heat_section
    assert not c.advanced_check.isChecked() and hs.check.isVisibleTo(win)  # a style: in the Simple view
    seen = []
    c.effects_changed.connect(seen.append)
    assert not hs.check.isChecked() and not hs.settings_visible()
    assert "not a real temperature" in hs.hint.text()
    hs.check.setChecked(True)
    assert hs.settings_visible() and seen[-1].heat == 1
    assert _wait(qapp, lambda: win._pipeline._colour is not None)
    hs.palette.setCurrentIndex(2)
    c.effect_sliders["heat_width"].slider.setValue(-40)
    assert _wait(qapp, lambda: settings.value("effects/heat_width", type=float) == -40)
    assert settings.value("effects/heat_palette", type=float) == 2 and settings.value("effects/heat", type=float) == 1
    hs.check.setChecked(False)  # off: settings hidden but kept, and no colour table
    assert not hs.settings_visible() and c.effects().heat_palette == 2
    assert _wait(qapp, lambda: not win._colour_busy and win._pipeline._colour is None)
    hs.check.setChecked(True)
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.effects() == Adjustments(heat=1, heat_palette=2, heat_width=-40)
    assert win2.controls.heat_section.settings_visible() and win2.controls.heat_section.palette.currentIndex() == 2
    win2.controls.advanced_check.setChecked(True)  # Advanced open or closed: Heat's settings stay
    win2.controls.advanced_check.setChecked(False)
    assert win2.controls.heat_section.settings_visible() and not win2.controls.advanced_note.isVisibleTo(win2)
    win2.controls.effects_reset_button.click()
    assert not win2.controls.heat_section.settings_visible() and win2.controls.effects().is_identity
    win2.close()


def test_colour_mix_bands_keep_their_own_values(qapp, settings):
    win, _ = make_window(settings)
    c = win.controls
    seen = []
    c.effects_changed.connect(seen.append)
    c.mix_rows["hue"].slider.setValue(40)  # red, still inside the debounce
    c.band_buttons["blue"].click()  # switching band sends red's change first
    assert seen and seen[-1].mix_red_hue == 40 and seen[-1].mix_blue_hue == 0
    assert c.mix_rows["hue"].value() == 0 and c.band_buttons["red"].text().endswith("•")
    c.mix_rows["sat"].slider.setValue(-25)
    QTest.qWait(150)
    assert seen[-1].mix_blue_sat == -25 and seen[-1].mix_red_hue == 40
    QTest.mouseDClick(c.mix_rows["sat"].slider, Qt.MouseButton.LeftButton)  # resets blue only
    assert c.effects().mix_blue_sat == 0 and c.effects().mix_red_hue == 40
    assert _wait(qapp, lambda: settings.value("effects/mix_red_hue", type=float) == 40)
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.effects().mix_red_hue == 40 and win2.controls.band_buttons["red"].text().endswith("•")
    win2.controls.band_buttons["red"].click()
    assert win2.controls.mix_rows["hue"].value() == 40
    win2.controls.effects_reset_button.click()
    assert win2.controls.effects().is_identity and win2.controls.mix_rows["hue"].value() == 0
    assert not win2.controls.band_buttons["red"].text().endswith("•")
    win2.close()


def test_grading_regions_are_separate_from_colour_mix(qapp, settings):
    win, _ = make_window(settings)
    c = win.controls
    seen = []
    c.effects_changed.connect(seen.append)
    c.mix_rows["hue"].slider.setValue(30)
    QTest.qWait(150)
    c.grade_rows["hue"].slider.setValue(200)  # shadows
    c.grade_rows["sat"].slider.setValue(50)
    c.region_buttons["highlights"].click()  # sends the shadows change first
    assert seen[-1].grade_shadows_sat == 50 and seen[-1].grade_shadows_hue == 200
    assert c.grade_rows["sat"].value() == 0 and c.region_buttons["shadows"].text().endswith("•")
    c.region_buttons["shadows"].click()
    QTest.mouseDClick(c.grade_rows["sat"].slider, Qt.MouseButton.LeftButton)
    adj = c.effects()
    assert adj.grade_shadows_sat == 0 and adj.grade_shadows_hue == 200 and adj.mix_red_hue == 30
    c.effect_sliders["grade_balance"].slider.setValue(-40)
    assert _wait(qapp, lambda: settings.value("effects/grade_balance", type=float) == -40)
    win.close()


def test_film_sliders_work_without_a_look_and_skip_the_colour_bake(qapp, settings):
    win, _ = make_window(settings)
    c = win.controls
    win._pipeline.output_size = (64, 36)
    requests = win._colour_request  # after start-up
    c.effect_sliders["fx_grain"].slider.setValue(50)
    c.effect_sliders["fx_vignette"].slider.setValue(-40)
    assert _wait(qapp, lambda: win._pipeline._look is not None and not win._film_busy)
    fx = win._pipeline._look.look.effects
    assert fx.grain > 0 and fx.vignette > 0  # negative slider = darker corners
    assert win._pipeline._colour is None and win._colour_request == requests  # no colour work for film sliders
    assert settings.value("effects/fx_grain", type=float) == 50
    c.effect_sliders["fx_zoom"].slider.setValue(50)
    c.effect_sliders["fx_pan_x"].slider.setValue(100)
    assert _wait(qapp, lambda: win._pipeline._zoom[0] == 50)
    crop = win._pipeline.zoom_crop(1920, 1080)
    assert crop[0] + crop[2] == 1920  # panned fully right
    c.effects_reset_button.click()
    assert _wait(qapp, lambda: win._pipeline._look is None and not win._film_busy)
    assert win._pipeline.zoom_crop(1920, 1080) is None
    win.close()


def test_look_at_zero_strength_keeps_the_sliders(qapp, settings):
    win, _ = make_window(settings)
    win.controls.look_buttons["dreamy"].click()
    win.controls.set_look_strength_pct(0)
    win._on_look_strength(0)
    win.controls.effect_sliders["fx_vignette"].slider.setValue(-50)
    assert _wait(qapp, lambda: win._pipeline._look is not None and not win._film_busy)
    fx = win._pipeline._look.look.effects
    assert fx.vignette > 0 and fx.glow == 0  # the slider's vignette, none of the look's glow
    win.close()


def _shown(c, widget) -> bool:
    return widget.isVisibleTo(c)  # the test windows are never shown, so isVisible() is always False


def test_effects_card_simple_view_by_default_advanced_remembered(qapp, settings):
    from phonecam.effects import SIMPLE_KEYS, SLIDERS_BY_KEY

    win, _ = make_window(settings)
    c = win.controls
    form = c._effects_form
    assert not c.advanced() and not _shown(c, c.advanced_note)
    for key in SIMPLE_KEYS:
        assert _shown(c, c.effect_sliders[key])
        assert form.labelForField(c.effect_sliders[key]).text() == SLIDERS_BY_KEY[key].label
    assert form.labelForField(c.effect_sliders["exposure"]).text() == "Brightness"
    for key in ("highlights", "tint", "vibrance", "fx_grain", "fx_clarity", "grade_balance"):
        assert not _shown(c, c.effect_sliders[key])
    assert not _shown(c, c.mix_rows["hue"]) and not _shown(c, c.band_buttons["red"])
    assert not c.effect_sliders["fx_pan_x"].isEnabled()  # nothing to pan at Zoom 0
    c.effect_sliders["fx_zoom"].slider.setValue(20)
    assert c.effect_sliders["fx_pan_x"].isEnabled()

    c.advanced_check.click()  # user toggles: remembered
    assert c.advanced() and _shown(c, c.effect_sliders["fx_grain"]) and _shown(c, c.effect_sliders["tint"])
    assert not _shown(c, c.mix_rows["hue"]) and not _shown(c, c.effect_sliders["grade_balance"])  # closed sections
    header, _rows = c._effect_groups["Colour mix"]
    header.click()
    assert _shown(c, c.mix_rows["hue"]) and _shown(c, c.band_buttons["red"])
    assert not _shown(c, c.grade_rows["hue"])
    assert settings.value("effects/advanced", type=bool)
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.advanced() and _shown(win2.controls, win2.controls.effect_sliders["fx_grain"])
    win2.controls.advanced_check.click()
    assert not settings.value("effects/advanced", type=bool)
    win2.close()


def test_effects_advanced_in_use_note_and_reset_all(qapp, settings):
    win, _ = make_window(settings)
    c = win.controls
    c.set_effects(Adjustments(exposure=0.5))  # Simple only: nothing hidden is changed
    assert not _shown(c, c.advanced_note)
    c.set_effects(Adjustments(exposure=0.5, mix_red_hue=20))  # e.g. a preset with Advanced values
    assert _shown(c, c.advanced_note)
    header, _rows = c._effect_groups["Colour mix"]
    assert "•" in header.text()  # a closed section says it holds a change
    c.advanced_show_button.click()
    assert c.advanced() and not _shown(c, c.advanced_note) and settings.value("effects/advanced", type=bool)
    c.set_advanced(False)
    assert _shown(c, c.advanced_note)
    c.effects_reset_button.click()  # resets every slider, hidden ones too
    assert c.effects().is_identity and not _shown(c, c.advanced_note) and "•" not in header.text()
    win.close()


def test_effects_advanced_note_follows_restored_settings(qapp, settings):
    settings.setValue("effects/fx_grain", 30.0)
    win, _ = make_window(settings)
    assert win.controls.effects().fx_grain == 30 and not win.controls.advanced()
    assert _shown(win.controls, win.controls.advanced_note)
    win.close()


def test_phone_battery_shows_in_the_source_card(qapp, settings):
    win, _ = make_window(settings)
    win.show()
    label = win.phone_battery_label
    assert label.isHidden()
    win._connected = True
    win._on_stats({"fps": 30, "mbps": 8, "hw": True, "battery": 85, "charging": True})
    assert not label.isHidden() and label.text() == "Phone battery 85% · charging"
    assert label.property("role") != "error"
    win._on_stats({"fps": 30, "mbps": 8, "hw": True, "battery": 15, "charging": False})
    assert label.text() == "Phone battery 15% · low" and label.property("role") == "error"
    win._on_stats({"fps": 30, "mbps": 8, "hw": True, "battery": 15, "charging": True})
    assert label.property("role") != "error"  # charging: no warning
    win._on_stats({"fps": 25, "source": "Webcam"})  # a local source has no phone battery: line stays as it was
    win._on_state("stopped")
    assert label.isHidden()
    win._connected = False
    win.close()


def test_camera_list_uses_the_phones_lens_names(qapp):
    from phonecam.controls import ControlPanel, camera_label

    assert camera_label({"id": "0:7", "facing": "back", "label": "Tele 5×"}) == "Tele 5×"
    assert camera_label({"id": "1", "facing": "front"}) == "1 (front)"  # an older phone: no label
    assert camera_label({"id": "2", "label": "  "}) == "2"
    panel = ControlPanel()
    cams = [{"id": "0", "facing": "back", "label": "Back", "zoom": [0.6, 10]},
            {"id": "0:7", "facing": "back", "label": "Tele 5×", "zoom": [1, 1]}]
    panel.set_hello({"cameras": cams, "codecs": ["h264"]})
    assert [panel.camera_combo.itemText(i) for i in range(panel.camera_combo.count())] == ["Back", "Tele 5×"]


def _preset_panel(settings):
    from phonecam.presets import BUILTINS, Preset
    win = make_window(settings)[0]
    win.presets.save(Preset("Warm", {}))  # a real file: picking an unknown name now warns
    c = win.controls
    c.set_presets(BUILTINS + [Preset("Warm", {})], "")
    return c


def _choose(c, text):
    c.preset_combo.setCurrentIndex(c.preset_combo.findText(text))


def test_preset_row_lists_and_enables(qapp, settings):
    c = _preset_panel(settings)
    assert c.preset_combo.count() == 16  # None, 11 film recipes, 3 ASCII styles, Warm
    assert c.preset_combo.itemText(0) == "None"
    _choose(c, "Kodak Gold 200 (built-in)")
    assert not c.preset_save_button.isEnabled()
    assert not c.preset_actions["rename"].isEnabled()
    assert not c.preset_actions["delete"].isEnabled()
    _choose(c, "Warm")
    assert c.preset_save_button.isEnabled()
    assert c.preset_actions["rename"].isEnabled()
    assert c.preset_actions["delete"].isEnabled()


def test_preset_selected_signal(qapp, settings):
    c = _preset_panel(settings)
    got = []
    c.preset_selected.connect(got.append)
    _choose(c, "Warm")
    _choose(c, "None")
    assert got == ["Warm", ""]


def test_reset_all_selects_none(qapp, settings):
    c = _preset_panel(settings)
    _choose(c, "Warm")
    got = []
    c.preset_selected.connect(got.append)
    c.effects_reset_button.click()
    assert c.current_preset() == ""
    assert got == []


def test_modified_marker(qapp, settings):
    c = _preset_panel(settings)
    _choose(c, "Warm")
    c.set_preset_modified(True)
    assert c.preset_combo.currentText().endswith(" •")
    c.set_preset_modified(False)
    assert c.preset_combo.currentText() == "Warm"
    assert c.current_preset() == "Warm"


def _no_marker(c):
    return not any(c.preset_combo.itemText(i).endswith(" •") for i in range(c.preset_combo.count()))


def test_marker_cleared_on_reset_all(qapp, settings):
    c = _preset_panel(settings)
    _choose(c, "Warm")
    c.set_preset_modified(True)
    c.effects_reset_button.click()
    assert _no_marker(c)


def test_marker_cleared_on_selection_change(qapp, settings):
    c = _preset_panel(settings)
    _choose(c, "Warm")
    c.set_preset_modified(True)
    _choose(c, "None")
    assert _no_marker(c)


def test_set_presets_clears_marker(qapp, settings):
    from phonecam.presets import BUILTINS, Preset
    c = _preset_panel(settings)
    _choose(c, "Warm")
    c.set_preset_modified(True)
    c.set_presets(BUILTINS + [Preset("Warm", {})], "Warm")
    assert _no_marker(c) and c.current_preset() == "Warm"


# -- effect presets ---------------------------------------------------------

def _preset_text(win):
    return win.controls.preset_combo.currentText().replace(" (built-in)", "")


def _pick(win, name):
    combo = win.controls.preset_combo
    combo.setCurrentIndex(combo.findData(name))


def test_apply_preset_sets_sliders_and_remembers(qapp, settings):
    win = make_window(settings)[0]
    _pick(win, "Kodak Gold 200")
    assert win.controls.effects().contrast == 10
    assert settings.value("effects/preset", "", type=str) == "Kodak Gold 200"
    win.close()


def test_save_as_then_modified_marker(qapp, settings, monkeypatch):
    win = make_window(settings)[0]
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "Warm")
    win.controls.set_effects(win.controls.effects().with_value("contrast", 5))
    win.controls.preset_save_as.emit()
    assert win.presets.get("Warm") is not None
    assert win.controls.current_preset() == "Warm"
    assert not _preset_text(win).endswith("•")
    win.controls.set_effects(win.controls.effects().with_value("contrast", 20))
    win.apply_effects(win.controls.effects())
    assert _preset_text(win) == "Warm •"
    win.controls.preset_save.emit()
    assert win.presets.get("Warm").values["contrast"] == 20
    assert _preset_text(win) == "Warm"
    win.close()


def test_save_as_existing_asks(qapp, settings, monkeypatch):
    win = make_window(settings)[0]
    names = iter(["Warm", " Warm "])
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: next(names))
    win.controls.set_effects(win.controls.effects().with_value("contrast", 5))
    win.controls.preset_save_as.emit()
    win.controls.set_effects(win.controls.effects().with_value("contrast", 40))
    asked = []
    monkeypatch.setattr(win, "_ask_yes", lambda *a, **k: asked.append(a) or False)
    win.controls.preset_save_as.emit()
    assert len(asked) == 1
    assert win.presets.get("Warm").values["contrast"] == 5
    win.close()


def test_delete_keeps_sliders(qapp, settings, monkeypatch):
    win = make_window(settings)[0]
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "Warm")
    win.controls.set_effects(win.controls.effects().with_value("contrast", 5))
    win.controls.preset_save_as.emit()
    before = win.controls.effects()
    monkeypatch.setattr(win, "_ask_yes", lambda *a, **k: True)
    win.controls.preset_delete.emit()
    assert win.presets.get("Warm") is None
    assert win.controls.current_preset() == ""
    assert win.controls.effects() == before
    assert settings.value("effects/preset", "x", type=str) == ""
    win.close()


def test_rename_user_preset(qapp, settings, monkeypatch):
    win = make_window(settings)[0]
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "Warm")
    win.controls.preset_save_as.emit()
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "Cool")
    win.controls.preset_rename.emit()
    assert win.presets.get("Warm") is None and win.presets.get("Cool") is not None
    assert win.controls.current_preset() == "Cool"
    assert settings.value("effects/preset", "", type=str) == "Cool"
    win.close()


def test_import_bad_file_warns(qapp, settings, monkeypatch, tmp_path):
    win = make_window(settings)[0]
    bad = tmp_path / "bad.json"
    bad.write_text("nope", encoding="utf-8")
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(bad))
    calls = []
    monkeypatch.setattr(win, "_warn", lambda *a: calls.append(a))
    win.controls.preset_import.emit()
    assert len(calls) == 1
    win.close()


def _answer_message_box(click: str) -> dict:
    """Click a button of the next message box, by the name of its StandardButton. The dict gets what it showed."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    seen: dict = {}
    timer = QTimer()

    def look() -> None:
        box = QApplication.activeModalWidget()
        if isinstance(box, QMessageBox):
            timer.stop()
            seen.update(format=box.textFormat(), title=box.windowTitle(), text=box.text(), icon=box.icon(),
                        buttons=box.standardButtons(), default=box.defaultButton())
            box.button(getattr(QMessageBox.StandardButton, click)).click()

    timer.timeout.connect(look)
    timer.start(10)
    seen["timer"] = timer  # alive for as long as the caller holds the dict
    return seen


def test_import_message_shows_file_text_as_written(qapp, settings, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox

    f = tmp_path / "shared.json"
    f.write_text(json.dumps({"pixe11_preset": '<img src="x">', "name": "Shared", "values": {}}), encoding="utf-8")
    win = make_window(settings)[0]
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(f))
    seen = _answer_message_box("Ok")
    win.controls.preset_import.emit()
    assert seen["format"] == Qt.TextFormat.PlainText
    assert '<img src="x">' in seen["text"]
    assert seen["title"] == "Import preset"
    assert seen["icon"] == QMessageBox.Icon.Warning
    assert seen["buttons"] == QMessageBox.StandardButton.Ok
    win.close()


@pytest.mark.parametrize("click, result", [("Yes", True), ("No", False)])
def test_ask_message_is_plain_text(qapp, settings, click, result):
    from PySide6.QtWidgets import QMessageBox

    win = make_window(settings)[0]
    seen = _answer_message_box(click)
    assert win._ask_yes("Delete preset", 'Delete the preset "<b>x</b>"?') is result
    assert seen["format"] == Qt.TextFormat.PlainText
    assert seen["text"] == 'Delete the preset "<b>x</b>"?'
    assert seen["title"] == "Delete preset"
    assert seen["icon"] == QMessageBox.Icon.Question
    assert seen["buttons"] == QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
    assert seen["default"] is None
    win.close()


def test_export_then_import(qapp, settings, monkeypatch, tmp_path):
    win = make_window(settings)[0]
    out = tmp_path / "gold.json"
    _pick(win, "Kodak Gold 200")
    monkeypatch.setattr(win, "_ask_save_path", lambda name: str(out))
    win.controls.preset_export.emit()
    assert out.is_file()
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(out))
    win.controls.preset_import.emit()
    assert win.controls.current_preset() == "Kodak Gold 200 (2)"
    win.close()


@pytest.mark.parametrize("answer", [False, True], ids=["no", "yes"])
def test_import_asks_before_it_uses_preset_overlays(qapp, settings, monkeypatch, tmp_path, answer):
    from phonecam.overlay import Layer
    from phonecam.presets import Preset, to_json
    from test_overlay import write_png

    logo = write_png(tmp_path / "logo.png", np.full((20, 40, 4), 255, np.uint8))
    f = tmp_path / "shared.json"
    f.write_text(to_json(Preset("Shared", {"contrast": 10.0}, overlays=(Layer(logo),))), encoding="utf-8")
    win = make_window(settings)[0]
    asked = []
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(f))
    monkeypatch.setattr(win, "_ask_yes", lambda *a: asked.append(a) or answer)
    win.controls.preset_import.emit()
    assert asked == [("Import preset", "This preset puts these files from your PC on the camera:\n\n"
                      f"{logo}\n\nUse them? No imports the colours and effects only.")]
    assert win.controls.current_preset() == "Shared"
    assert [e.layer.path for e in win._overlays._entries] == ([logo] if answer else [])
    win.close()


@pytest.mark.parametrize("count, more", [(8, 0), (11, 3)])
def test_import_question_lists_at_most_eight_paths(qapp, settings, monkeypatch, tmp_path, count, more):
    from phonecam.overlay import Layer
    from phonecam.presets import Preset, to_json

    paths = [rf"C:\Logos\{i}.png" for i in range(count)]
    f = tmp_path / "shared.json"
    f.write_text(to_json(Preset("Shared", {}, overlays=tuple(Layer(p) for p in paths))), encoding="utf-8")
    win = make_window(settings)[0]
    asked = []
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(f))
    monkeypatch.setattr(win, "_ask_yes", lambda *a: asked.append(a) or False)
    win.controls.preset_import.emit()
    listed = "\n".join(paths[:8]) + (f"\nand {more} more" if more else "")
    assert f":\n\n{listed}\n\nUse them?" in asked[0][1]
    win.close()


def test_the_status_message_is_shown_as_written(qapp, settings):
    win = make_window(settings)[0]
    win._on_message('<img src="x">')
    assert win.message_label.textFormat() == Qt.TextFormat.PlainText
    assert win.message_label.text() == '<img src="x">'
    win.close()


def test_labels_with_outside_text_are_plain(qapp, settings):
    win = make_window(settings)[0]
    labels = [win.state_label, win.image_label, win.decode_label, win.vcam_label, win.audio_label, win.battery_label,
              win.usb_hint, win.mic_hint, win.controls.lut_name_label, win.controls.voice_hint,
              win.controls.depth_section.status, win.capture_bar.saved_label, win.settings_panel.update_status,
              *win.settings_panel.capture_rows.values()]
    assert [lbl.textFormat() for lbl in labels] == [Qt.TextFormat.PlainText] * len(labels)
    win.close()


def test_release_notes_keep_the_page_address_inside_its_link(qapp):
    from phonecam.update_bar import ReleaseNotesDialog
    from phonecam.updates import Release

    page = "https://127.0.0.1/a) <b>x</b> [y](z"
    dialog = ReleaseNotesDialog(Release("9.0.0", "", page, page))
    assert dialog.notes.toPlainText().strip() == "No notes. See the release page."


def test_missing_remembered_preset(qapp, settings):
    settings.setValue("effects/preset", "Gone")
    win = make_window(settings)[0]
    assert win.controls.current_preset() == ""
    win.close()


def test_reset_all_remembers_no_preset(qapp, settings):
    win = make_window(settings)[0]
    _pick(win, "Kodak Gold 200")
    win.controls.effects_reset_button.click()
    assert settings.value("effects/preset", "x", type=str) == ""
    win.close()


def test_startup_marks_modified_preset(qapp, settings):
    settings.setValue("effects/preset", "Kodak Gold 200")
    settings.setValue("effects/contrast", 11.0)
    win = make_window(settings)[0]
    assert win.controls.current_preset() == "Kodak Gold 200"
    assert _preset_text(win) == "Kodak Gold 200 •"
    win.close()


def test_import_rounds_to_step_no_marker(qapp, settings, monkeypatch, tmp_path):
    from phonecam.presets import PresetStore
    win = make_window(settings)[0]
    f = tmp_path / "odd.json"
    f.write_text('{"pixe11_preset": 1, "name": "Odd", "values": {"contrast": 10.5, "exposure": 0.123}}',
                 encoding="utf-8-sig")
    monkeypatch.setattr(win, "_ask_open_path", lambda: str(f))
    win.controls.preset_import.emit()
    assert win.controls.current_preset() == "Odd"
    assert not _preset_text(win).endswith("•")
    win.close()


def test_selecting_removed_preset_warns_and_keeps_sliders(qapp, settings, monkeypatch):
    win = make_window(settings)[0]
    monkeypatch.setattr(win, "_ask_text", lambda *a, **k: "Warm")
    win.controls.set_effects(win.controls.effects().with_value("contrast", 5))
    win.controls.preset_save_as.emit()
    _pick(win, "")
    for f in win.presets.folder.glob("*.json"):
        f.unlink()
    calls = []
    monkeypatch.setattr(win, "_warn", lambda *a: calls.append(a))
    before = win.controls.effects()
    _pick(win, "Warm")
    assert len(calls) == 1
    assert win.controls.current_preset() == ""
    assert win.controls.effects() == before
    assert win.controls.preset_combo.findData("Warm") < 0
    win.close()


def test_slider_changes_do_not_reread_the_folder(qapp, settings, caplog):
    import logging
    d = Path(settings.fileName()).parent / "presets"
    d.mkdir(parents=True, exist_ok=True)
    (d / "bad.json").write_text("{", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="phonecam.presets"):
        win = make_window(settings)[0]
        assert len([r for r in caplog.records if "bad.json" in r.getMessage()]) == 1  # read at start
        _pick(win, "Kodak Gold 200")
        caplog.clear()
        for v in (1, 2, 3, 4):
            win.controls.set_effects(win.controls.effects().with_value("contrast", v))
            win.apply_effects(win.controls.effects())
    assert not [r for r in caplog.records if "bad.json" in r.getMessage()]
    win.close()


def test_export_enabled_only_with_a_preset(qapp, settings):
    win = make_window(settings)[0]
    assert not win.controls.preset_actions["export"].isEnabled()
    _pick(win, "Kodak Gold 200")
    assert win.controls.preset_actions["export"].isEnabled()
    _pick(win, "")
    assert not win.controls.preset_actions["export"].isEnabled()
    win.close()


def test_export_suggests_a_clean_file_name(qapp, settings, monkeypatch):
    from phonecam.presets import Preset
    win = make_window(settings)[0]
    win.presets.save(Preset("Warm: v2?", {}))
    win._refresh_presets("Warm: v2?")
    got = []
    monkeypatch.setattr(win, "_ask_save_path", lambda name: got.append(name) or "")
    win.controls.preset_export.emit()
    assert got == ["Warm_ v2_"]
    win.close()


def test_theme_and_accent_apply_live_and_are_remembered(qapp, settings):
    from phonecam import theme

    win, _ = make_window(settings)
    win.set_theme("light", "#3d7bff")
    assert theme.current_mode() == "light" and theme.COLORS["accent"] == "#3d7bff"
    assert "#3d7bff" in qapp.styleSheet()
    assert settings.value("ui/theme") == "light" and settings.value("ui/accent") == "#3d7bff"
    win.settings_panel.accent_changed.emit("#ec4899")  # a swatch click
    assert settings.value("ui/accent") == "#ec4899" and settings.value("ui/theme") == "light"
    win.close()
    theme.set_theme("dark", None)
    win2, _ = make_window(settings)  # restored at start
    assert theme.current_mode() == "light" and theme.COLORS["accent"] == "#ec4899"
    win2.show_settings()
    assert win2.settings_panel.isVisible() and win2.settings_panel.theme_seg.currentData() == "light"
    win2.settings_panel.hide()
    win2.close()


def test_usage_timer_follows_stats_and_is_logged(qapp, settings):
    win, _ = make_window(settings)
    clock = [1000.0]
    win.usage._clock = lambda: clock[0]
    assert win.usage_label.text() == "Not in use"
    win._connected = True
    win._on_stats({"fps": 30, "camera_active": True, "mic_active": False})
    clock[0] += 65
    win._on_stats({"fps": 30, "camera_active": True, "mic_active": True})
    assert win.usage_label.text() == "Camera + mic 1:05"
    clock[0] += 10
    win._disconnect()
    assert win.usage_label.text() == "Not in use"
    assert len(win.usage.history) == 1 and win.usage.history[0].kind == "Camera + mic"
    win.show_settings()
    assert win.settings_panel.history_list.count() == 1
    win.settings_panel.hide()
    win.close()
    win2, _ = make_window(settings)
    assert len(win2.usage.history) == 1 and win2.usage.history[0].seconds == 75
    win2.settings_panel.clear_history.emit()
    assert win2.usage.history == [] and settings.value("usage/history") == "[]"
    win2.close()


def test_photo_and_recording_from_the_capture_bar(qapp, settings, fake_phone, tmp_path):
    import av

    settings.setValue("capture/photos_dir", str(tmp_path / "photos"))
    settings.setValue("capture/videos_dir", str(tmp_path / "videos"))
    win, _ = make_window(settings)
    bar = win.capture_bar
    try:
        assert not bar.photo_button.isEnabled() and not bar.record_button.isEnabled()  # no video yet
        win.connect_to(f"127.0.0.1:{fake_phone.port}", fake_phone.code)
        assert pump(qapp, bar.photo_button.isEnabled, 5.0)

        win.take_photo()
        assert pump(qapp, lambda: list((tmp_path / "photos").glob("*.png")), 3.0)
        assert pump(qapp, lambda: bar.saved_label.text().startswith("Saved Pixe11 photo"), 1.0)
        assert bar.open_button.isVisibleTo(win)

        win.toggle_recording()
        assert win._recorder.recording and bar.record_button.recording
        pump(qapp, lambda: False, 1.2)
        assert bar.time_label.text() != ""
        win.toggle_recording()
        assert not bar.record_button.recording
        assert pump(qapp, lambda: bar.saved_label.text().startswith("Saved Pixe11 video"), 10.0), bar.saved_label.text()
        [video] = list((tmp_path / "videos").glob("*.mp4"))
        with av.open(str(video)) as c:
            assert c.streams.video and c.streams.audio  # the phone's mic is in the video
            assert sum(1 for _ in c.decode(video=0)) > 5

        win.toggle_recording()  # a recording still running at Disconnect is finished, not lost
        assert win._recorder.recording
        pump(qapp, lambda: False, 0.5)
        win.disconnect_button.click()
        assert not bar.photo_button.isEnabled() and not bar.record_button.isEnabled()
        ok = pump(qapp, lambda: len(list((tmp_path / "videos").glob("*.mp4"))) == 2 and not win._saving_video, 10.0)
        assert ok, (list((tmp_path / "videos").iterdir()), win._saving_video, bar.saved_label.text())
    finally:
        win.close()


def test_a_recording_that_fails_stops_and_says_why(qapp, settings, fake_phone, tmp_path):
    settings.setValue("capture/videos_dir", str(tmp_path / "videos"))
    win, _ = make_window(settings)
    bar = win.capture_bar
    try:
        win.connect_to(f"127.0.0.1:{fake_phone.port}", fake_phone.code)
        assert pump(qapp, bar.photo_button.isEnabled, 5.0)
        win.toggle_recording()
        pump(qapp, lambda: False, 1.0)
        win._rec_tick.start(60_000)  # this test calls the tick itself
        win._show_recording()
        assert win._rec_tick.isActive() and bar.record_button.recording  # all is well: it goes on
        win._recorder.failed = "No space left on device"
        win._show_recording()
        assert not win._rec_tick.isActive() and not bar.record_button.recording
        assert pump(qapp, lambda: not win._saving_video, 10.0)
        [video] = list((tmp_path / "videos").glob("*.mp4"))
        assert bar.saved_label.text() == (
            f"Recording stopped: No space left on device. The part before that is in {video.name}.")
        assert bar.saved_label.property("role") == "error"
        assert bar.open_button.isVisibleTo(win) and win._last_capture == video
        assert not win._recorder.recording and bar.record_button.isEnabled()  # a new one can start
    finally:
        win.close()


@pytest.mark.parametrize("at_stop, start", [(False, "Recording stopped"), (True, "The recording could not be finished")])
@pytest.mark.parametrize("playable, kept, end", [
    (True, True, "The part before that is in a.mp4."),
    (False, True, "a.mp4 may not play."),
    (False, False, "Nothing could be saved."),
])
def test_a_recording_error_says_what_is_left(qapp, settings, tmp_path, at_stop, start, playable, kept, end):
    from phonecam.capture import RecordingResult

    win, _ = make_window(settings)
    bar, photo, video = win.capture_bar, tmp_path / "photo.png", tmp_path / "a.mp4"
    try:
        win._on_photo_saved(str(photo), "")  # an earlier capture, with its folder button
        win._on_recording_done(RecordingResult(video, 1.0, 30, 0, "libx264", "No space left on device",
                                               at_stop=at_stop, playable=playable, kept=kept))
        assert bar.saved_label.text() == f"{start}: No space left on device. {end}"
        assert bar.saved_label.property("role") == "error"
        assert bar.open_button.isVisibleTo(win) == kept
        assert win._last_capture == (video if kept else photo)
    finally:
        win.close()


def test_capture_folders_default_to_pictures_and_videos(qapp, settings, tmp_path):
    from phonecam import capture

    win, _ = make_window(settings)
    try:
        assert win.capture_dir("photos") == capture.default_photos_dir()
        assert win.capture_dir("videos") == capture.default_videos_dir()
        settings.setValue("capture/videos_dir", str(tmp_path))
        assert win.capture_dir("videos") == tmp_path
        win.show_settings()
        assert win.settings_panel.capture_rows["videos"].toolTip() == str(tmp_path)
        win.settings_panel.hide()
    finally:
        win.close()


def test_effects_lens_strength_and_mode_are_remembered_and_reset(qapp, settings):
    from phonecam import lens

    win, _ = make_window(settings)
    c = win.controls
    assert [c.lens_mode.itemText(i) for i in range(c.lens_mode.count())] == ["Fill", "Circle"]
    seen = []
    c.effects_changed.connect(seen.append)
    c.effect_sliders["fx_lens"].slider.setValue(-40)
    c.lens_mode.setCurrentIndex(1)
    assert seen and seen[-1].fx_lens == -40 and seen[-1].fx_lens_mode == lens.CIRCLE
    assert _wait(qapp, lambda: win._pipeline._lens_target == (-40.0, lens.CIRCLE))
    assert win._pipeline._colour is None  # the lens never touches the colour table
    assert settings.value("effects/fx_lens_mode", type=float) == 1
    win.close()

    win2, _ = make_window(settings)
    assert win2.controls.effects() == Adjustments(fx_lens=-40, fx_lens_mode=1)
    assert win2.controls.lens_mode.currentText() == "Circle"
    win2.controls.effects_reset_button.click()
    assert win2.controls.effects().is_identity and win2.controls.lens_mode.currentText() == "Fill"
    win2.close()


def test_preview_click_focus_maps_through_the_lens(qapp, settings):
    import av

    from phonecam import lens

    win, _ = make_window(settings)
    sent = []
    win._pipeline.send_control = lambda cmd: sent.append(cmd) or True
    try:
        win.resize(1200, 700)
        win.show()
        win.controls.set_hello(FULL_HELLO)
        win._connected = True
        pl = win._pipeline
        pl.LENS_ASYNC = False
        pl.set_lens(60, lens.CIRCLE)
        frame = np.full((540 * 3 // 2, 960), 128, np.uint8)
        pl._transformed(av.VideoFrame.from_ndarray(frame, format="nv12"))
        win.preview.set_frame(np.zeros((540, 960, 3), np.uint8))
        qapp.processEvents()
        rect = win.preview._image_rect()

        def click(fx, fy):
            pos = QPointF(rect.x() + rect.width() * fx, rect.y() + rect.height() * fy).toPoint()
            QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=pos)

        click(0.04, 0.06)  # outside the circle: nothing to focus on
        assert sent == []
        click(0.6, 0.5)  # inside: sent where that point came from (barrel: nearer the centre)
        assert len(sent) == 1 and sent[0]["cmd"] == "focus_point"
        x, y = lens.source_point(0.6, 0.5, 60, lens.CIRCLE, 960, 540)
        assert sent[0]["x"] == pytest.approx(x, abs=0.01) and sent[0]["y"] == pytest.approx(y, abs=0.01)
        assert 0.5 < sent[0]["x"] < 0.595
    finally:
        win.close()


def test_effects_ascii_section_in_the_simple_view_with_settings_only_while_on(qapp, settings):
    from phonecam import ascii_fx
    from phonecam.effects import Adjustments

    win, _ = make_window(settings)
    c = win.controls
    a = c.ascii_section
    assert not c.advanced_check.isChecked()  # the switch is in the Simple view
    assert a.check.isVisibleTo(win) and not a.settings_visible() and win._pipeline._ascii is None
    seen = []
    c.effects_changed.connect(seen.append)
    a.check.setChecked(True)
    assert a.settings_visible() and seen[-1].ascii == 1 and not c.advanced_note.isVisibleTo(win)
    assert _wait(qapp, lambda: win._pipeline._ascii is not None)
    assert not c._effects_form.isRowVisible(a.text_edit) and not c._effects_form.isRowVisible(a.fg_button)
    a.chars.setCurrentIndex(ascii_fx.CUSTOM)  # the text box shows only for Custom
    assert c._effects_form.isRowVisible(a.text_edit)
    a.text_edit.setText(" xX")
    a.text_edit.textEdited.emit(" xX")
    assert _wait(qapp, lambda: win._pipeline._ascii.p.chars == " xX")
    a.colour.setCurrentIndex(ascii_fx.ONE)
    assert c._effects_form.isRowVisible(a.fg_button)
    a.set_colour("ascii_fg", 0x123456)
    assert a.fg_button.text() == "#123456" and win._pipeline._ascii.p.fg == 0x123456
    a.size.slider.setValue(4)  # 8 px
    assert _wait(qapp, lambda: settings.value("effects/ascii_size", type=float) == 8)
    assert a.size.label.text() == "16 px" and win._pipeline._ascii.cw == 16
    win.close()

    win2, _ = make_window(settings)  # remembered, the custom characters too
    c2 = win2.controls
    assert c2.effects() == Adjustments(ascii=1, ascii_chars=3, ascii_colour=1, ascii_fg=ascii_fx.fg_value(0x123456),
                                       ascii_size=8)
    assert c2.ascii_section.text() == " xX" and c2.ascii_section.settings_visible()
    assert win2._pipeline._ascii is not None and win2._pipeline._ascii.p.chars == " xX"
    c2.ascii_section.check.setChecked(False)  # off: settings hidden but kept, the effect gone
    assert not c2.ascii_section.settings_visible() and c2.effects().ascii_size == 8
    assert win2._pipeline._ascii is None
    c2.effects_reset_button.click()
    assert c2.effects().is_identity
    win2.close()


def test_ascii_style_presets_and_user_presets_keep_the_characters(qapp, settings):
    from phonecam import ascii_fx, theme
    from phonecam.presets import from_adjustments

    win, _ = make_window(settings)
    c = win.controls
    _choose(c, "Matrix (built-in)")
    assert c.ascii_section.check.isChecked() and win._pipeline._ascii.p.fg == ascii_fx.GREEN_RGB
    _choose(c, "Colour ASCII (built-in)")
    win.controls.ascii_section.colour.setCurrentIndex(ascii_fx.ACCENT)  # the accent colour follows the theme
    assert win._pipeline._ascii.p.fg == ascii_fx.parse_hex(theme.COLORS["accent"])
    win.set_theme(None, "#FF8800")
    assert win._pipeline._ascii.p.fg == 0xFF8800
    c.ascii_section.chars.setCurrentIndex(ascii_fx.CUSTOM)
    c.ascii_section.set_text("01")
    c.ascii_section.text_edit.textEdited.emit("01")
    win.presets.save(from_adjustments("Bits", c.effects(), "01"))
    win._refresh_presets("")
    c.ascii_section.set_text("zz")
    _choose(c, "Kodak Gold 200 (built-in)")  # a film recipe: ASCII off, the text box left alone
    assert win._pipeline._ascii is None and c.ascii_section.text() == "zz"
    _choose(c, "Bits")
    assert c.ascii_section.text() == "01" and win._pipeline._ascii.p.chars == "01"
    win.close()


def _fake_depth(monkeypatch):
    """A fake depth model for the window: the estimator runs a stand-in backend, never ONNX Runtime."""
    from phonecam import depth
    from test_depth import FakeBackend

    made = []
    real = depth.DepthEstimator

    def estimator():
        made.append(real(FakeBackend))
        return made[-1]

    monkeypatch.setattr(depth, "DepthEstimator", estimator)
    return made


def _put_model():
    from phonecam import depth

    depth.models_dir().mkdir(parents=True, exist_ok=True)
    with open(depth.model_path(), "wb") as f:
        f.truncate(depth.MODEL_BYTES)  # the right size is what model_ready checks


def test_effects_depth_asks_before_downloading_and_goes_back_off(qapp, settings, monkeypatch):
    made = _fake_depth(monkeypatch)
    win, _ = make_window(settings)
    c = win.controls
    ds = c.depth_section
    assert not c.advanced_check.isChecked() and ds.check.isVisibleTo(win)  # a style: in the Simple view
    assert not ds.check.isChecked() and not ds.settings_visible()
    asked = []
    monkeypatch.setattr(win, "_ask_yes", lambda *a: asked.append(a) or False)
    ds.check.setChecked(True)  # no model on this "PC": ask first; No = nothing downloaded, the switch off
    assert len(asked) == 1 and "50 MB" in asked[0][1] and "Apache-2.0" in asked[0][1]
    assert not ds.check.isChecked() and not c.effects().depth and win._depth_cancel is None and not made
    assert settings.value("effects/depth", type=float) == 0
    # Yes, but the download fails: a message, and the switch goes back off
    warned = []
    monkeypatch.setattr(win, "_warn", lambda *a: warned.append(a))
    monkeypatch.setattr(win, "_ask_yes", lambda *a: True)
    ds.check.setChecked(True)
    assert _wait(qapp, lambda: warned)
    assert "could not be downloaded" in warned[0][1] and not ds.check.isChecked() and not made
    win.close()


def test_effects_depth_downloads_then_runs_and_switches_modes(qapp, settings, monkeypatch):
    from phonecam import depth
    from phonecam.effects import Adjustments

    made = _fake_depth(monkeypatch)
    win, _ = make_window(settings)
    c = win.controls
    ds = c.depth_section
    c.advanced_check.setChecked(True)
    monkeypatch.setattr(win, "_ask_yes", lambda *a: True)
    gate = threading.Event()
    calls = []

    def download(progress=None, cancel=None):
        calls.append(cancel)
        progress(12_000_000, depth.MODEL_BYTES)
        gate.wait(5)
        _put_model()

    win._depth_download = download
    ds.check.setChecked(True)
    assert _wait(qapp, lambda: "12 of 50 MB" in ds.status.text())
    assert ds.check.isChecked() and win._pipeline._depth == (None, None)  # nothing runs until it's there
    gate.set()
    assert _wait(qapp, lambda: made and win._pipeline._depth[0] is made[0])
    assert ds.settings_visible() and ds.palette.isVisibleTo(c) and not ds.fog_colour.isVisibleTo(c)
    est, tables = win._pipeline._depth
    assert (tables.alpha == 256).all()
    ds.mode.setCurrentIndex(1)  # Depth fog: its own settings
    assert _wait(qapp, lambda: win._pipeline._depth[1] is not tables)
    assert ds.fog_colour.isVisibleTo(c) and not ds.palette.isVisibleTo(c)
    assert c.effect_sliders["depth_fog"].isVisibleTo(c) and not c.effect_sliders["depth_blend"].isVisibleTo(c)
    assert win._pipeline._depth[1].alpha[255] == 0 and win._pipeline._depth[0] is est  # the same model
    ds.mode.setCurrentIndex(2)  # Background blur: Distance and Blur, no colour lists
    assert _wait(qapp, lambda: win._pipeline._depth[1].blur > 0)
    assert c.effect_sliders["depth_blur"].isVisibleTo(c) and c.effect_sliders["depth_distance"].isVisibleTo(c)
    assert not c.effect_sliders["depth_fog"].isVisibleTo(c) and not ds.fog_colour.isVisibleTo(c)
    assert not ds.palette.isVisibleTo(c)
    ds.mode.setCurrentIndex(1)
    win._on_stats({"fps": 30.0, "depth": "CPU"})  # not connected: the stats are ignored
    assert settings.value("effects/depth_mode", type=float) == 1
    ds.check.setChecked(False)
    assert win._pipeline._depth == (None, None) and win._depth_est is None and not est.running
    assert c.effects() == Adjustments(depth_mode=1)
    win.close()

    win2, _ = make_window(settings)  # model there, Depth was off: stays off
    assert not win2.controls.depth_section.check.isChecked() and win2._depth_est is None
    win2.controls.advanced_check.setChecked(True)
    win2.controls.depth_section.check.setChecked(True)  # on again: no question, the model is there
    assert win2._pipeline._depth[0] is made[-1] and len(made) == 2
    win2.close()
    assert made[-1]._thread is None  # closing the window stops the model


def test_effects_depth_off_while_downloading_cancels(qapp, settings, monkeypatch):
    made = _fake_depth(monkeypatch)
    win, _ = make_window(settings)
    ds = win.controls.depth_section
    win.controls.advanced_check.setChecked(True)
    monkeypatch.setattr(win, "_ask_yes", lambda *a: True)
    cancels = []

    def download(progress=None, cancel=None):
        cancels.append(cancel)
        cancel.wait(5)
        from phonecam import depth
        raise depth.DownloadCancelled("cancelled")

    win._depth_download = download
    ds.check.setChecked(True)
    assert _wait(qapp, lambda: cancels)
    ds.check.setChecked(False)
    assert cancels[0].is_set() and win._depth_cancel is None
    qapp.processEvents()
    assert not made and not ds.check.isChecked() and ds.status.text() == ""
    win.close()


def test_effects_depth_saved_on_without_the_model_starts_off_without_asking(qapp, settings, monkeypatch):
    from phonecam.effects import Adjustments

    made = _fake_depth(monkeypatch)
    settings.setValue("effects/depth", 1.0)
    settings.setValue("effects/depth_mode", 1.0)
    asked = []
    from phonecam.ui import MainWindow

    monkeypatch.setattr(MainWindow, "_ask_yes", lambda *a: asked.append(a) or True)
    win, _ = make_window(settings)
    assert not asked and not made and win.controls.effects() == Adjustments(depth_mode=1)
    assert settings.value("effects/depth", type=float) == 0
    win.close()
    _put_model()  # with the model, a saved Depth starts again
    settings.setValue("effects/depth", 1.0)
    win2, _ = make_window(settings)
    assert made and win2._pipeline._depth[0] is made[0] and not asked
    assert _wait(qapp, lambda: made[0].ready)
    win2.close()
