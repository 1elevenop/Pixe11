import pytest

from phonecam import theme
from tools.fake_phone import FakePhone


@pytest.fixture(autouse=True)
def _default_theme():
    """The theme tokens are module state: every test starts and ends on Midnight + the default cobalt."""
    theme.set_theme("dark", theme.DEFAULT_ACCENT)
    yield
    theme.restyle("dark", theme.DEFAULT_ACCENT)  # also the app's stylesheet, if a test changed it


@pytest.fixture(autouse=True)
def _instant_changes(monkeypatch):
    """Colour/look fades and zoom easing off, so a test sees a setting on the next frame; the
    easing tests turn them back on."""
    from phonecam.pipeline import Pipeline

    monkeypatch.setattr(Pipeline, "FADE_S", 0.0)
    monkeypatch.setattr(Pipeline, "ZOOM_TAU", 0.0)


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch):
    """No test asks GitHub for releases; test_updates.py turns the check back on with a fake fetch."""
    from phonecam import updates

    monkeypatch.setattr(updates, "ENABLED", False)


@pytest.fixture
def fake_phone():
    phone = FakePhone()
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()
