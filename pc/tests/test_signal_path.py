import pytest
from PySide6.QtWidgets import QApplication

from phonecam import theme
from phonecam.signal_path import SignalPath


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_nodes_links_and_flow(qapp):
    path = SignalPath()
    path.resize(900, path.HEIGHT)
    assert not path.flowing and not path._timer.isActive()
    path.set_node(0, "Phone", ["HEVC 1920×1080 · 30 fps", "29.9 fps · 15.8 Mbit/s", "dropped"], "live")
    path.set_node(2, "Pixe11 camera", ["camera in use"], "nonsense")
    assert path.nodes[0].tone == "live" and path.nodes[2].tone == "idle"  # unknown tones fall back
    assert "Source: Phone (HEVC 1920×1080" in path.describe() and "Output: Pixe11 camera" in path.describe()
    path.set_link(0, "wi-fi · tcp")
    path.set_flow(True)
    assert path.flowing and path._timer.isActive()
    path._tick()
    assert path._phase > 0
    for mode in theme.THEMES:  # paints in both themes, flowing and idle, without errors
        theme.set_theme(mode, theme.DEFAULT_ACCENT)
        for on in (True, False):
            path.set_flow(on)
            assert not path.grab().isNull()
    assert not path._timer.isActive()


def test_legacy_red_accent_moves_to_cobalt_once(tmp_path):
    from PySide6.QtCore import QSettings

    from tests.test_ui import make_window

    QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("ui/accent", theme.LEGACY_ACCENT)
    win, _ = make_window(settings)
    try:
        assert theme.COLORS["accent"] == theme.DEFAULT_ACCENT and settings.value("ui/accent") == theme.DEFAULT_ACCENT
        # idle: the path shows the phone source, no look, and no flow
        assert win.signal_path.nodes[0].title == "Phone" and not win.signal_path.flowing
        assert win.state_dot.property("tone") == "idle"
    finally:
        win.close()
