import pytest

from phonecam import theme
from tools.fake_phone import FakePhone


@pytest.fixture(autouse=True)
def _default_theme():
    """The theme tokens are module state: every test starts and ends on dark + the default red."""
    theme.set_theme("dark", theme.DEFAULT_ACCENT)
    yield
    theme.restyle("dark", theme.DEFAULT_ACCENT)  # also the app's stylesheet, if a test changed it


@pytest.fixture
def fake_phone():
    phone = FakePhone()
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()
