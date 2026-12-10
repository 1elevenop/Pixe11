"""One instance per user (a second launch raises the first) and closing to the system tray."""
import os
import subprocess
import sys
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QSystemTrayIcon  # noqa: E402

from phonecam import single_instance  # noqa: E402
from test_ui import make_window, pump, qapp, settings  # noqa: E402,F401


def test_server_name_is_per_settings_file():
    assert single_instance.server_name() == single_instance.server_name()
    assert single_instance.server_name("a.ini") != single_instance.server_name()
    assert single_instance.server_name("A.ini") == single_instance.server_name("a.ini")


def test_second_launch_hands_over_and_first_gets_the_message(qapp):
    name = f"Pixe11-test-{uuid.uuid4().hex}"
    assert not single_instance.hand_over(name, {})  # nobody running: this launch carries on
    server = single_instance.InstanceServer(name)
    got = []
    server.message.connect(got.append)
    code = ("import sys; from phonecam import single_instance as s; "
            f"sys.exit(0 if s.hand_over({name!r}, {{'connect': '10.0.0.2:4747', 'code': '1234'}}) else 1)")
    proc = subprocess.Popen([sys.executable, "-c", code])  # a second launch is another process
    assert pump(qapp, lambda: got and proc.poll() is not None, 10)
    assert proc.returncode == 0
    assert got == [{"connect": "10.0.0.2:4747", "code": "1234"}]


def test_second_launch_brings_the_window_back(qapp, settings):
    win, _ = make_window(settings)
    win.show()
    win.showMinimized()
    win.on_second_launch({"connect": None, "code": None})
    assert win.isVisible() and not win.isMinimized()
    win.close()


def test_close_to_tray_hides_and_quit_closes(qapp, settings, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr("phonecam.ui.QCoreApplication.quit", lambda: None)
    win, _ = make_window(settings)
    win.show()
    assert win.close() and not win.isVisible()  # off by default: closing closes
    win.show()
    win.show_settings()
    assert not win.settings_panel.close_to_tray.isChecked()
    win.settings_panel.close_to_tray.setChecked(True)
    win.settings_panel.hide()
    assert settings.value("window/close_to_tray", type=bool) is True
    assert win._tray is not None and win._tray.isVisible()
    assert not win.close()  # hidden, still running
    assert not win.isVisible()
    win.bring_to_front()
    assert win.isVisible()
    win.quit_app()
    assert not win.isVisible() and not win._tray.isVisible()
    qapp.setQuitOnLastWindowClosed(True)  # the tray setting turned it off for this shared app


def test_claim_is_held_once():
    name = f"Pixe11-test-{uuid.uuid4().hex}"
    first = single_instance.Claim(name)
    second = single_instance.Claim(name)
    assert first.owned and not second.owned
