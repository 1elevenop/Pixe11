import pytest
from PySide6.QtWidgets import QApplication

from phonecam import theme
from tools.fake_phone import FakePhone


@pytest.fixture(autouse=True)
def _default_theme():
    """The theme tokens are module state: every test starts and ends on Midnight + the default cobalt."""
    theme.set_theme("dark", theme.DEFAULT_ACCENT)
    clean = dict(theme.COLORS)
    yield
    # Restyle only after a change. Windows stay open after their tests (deleting them crashed the run, see below),
    # and restyling 200 of them took 3-4 s after every later test.
    app = QApplication.instance()
    if theme.COLORS != clean or (app is not None and app.styleSheet() not in ("", theme.stylesheet())):
        theme.restyle("dark", theme.DEFAULT_ACCENT)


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


@pytest.fixture(autouse=True)
def _no_usb_poll(monkeypatch):
    """No test runs this PC's adb or reads its network adapters; test_usb.py and test_tether.py use fakes."""
    from phonecam import tether, usb

    monkeypatch.setattr(usb, "ENABLED", False)
    monkeypatch.setattr(tether, "ENABLED", False)


@pytest.fixture(autouse=True)
def _no_depth_model(monkeypatch, tmp_path):
    """The depth model's folder is an empty temporary one (this PC may have the real 50 MB model) and nothing
    is downloaded; test_depth.py's one real-model test opts back in."""
    from phonecam import depth

    monkeypatch.setattr(depth, "models_dir", lambda: tmp_path / "models")

    def no_download(*_a, **_k):
        raise depth.DownloadError("no downloads in tests")

    monkeypatch.setattr(depth, "download_model", no_download)


@pytest.fixture(autouse=True)
def _no_real_camera_size_file(monkeypatch, tmp_path):
    """No test reads or writes the app's own file with the camera size: the default output gets a temporary one."""
    from phonecam import vcam

    monkeypatch.setattr(vcam, "camera_size_file", lambda: tmp_path / "camera-size.txt")


@pytest.fixture
def fake_phone():
    phone = FakePhone()
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()


def pytest_sessionfinish(session, exitstatus):
    """Only note the exit code: pytest_unconfigure ends the process without tearing Qt down. Closing and
    collecting leftover widgets here aborted the run on CI too, after every test had passed."""
    session.config._pixe11_exit = int(exitstatus)


def pytest_unconfigure(config):
    """End the process with pytest's own exit code once everything is printed, skipping Python's teardown.
    Qt objects destroyed during interpreter shutdown, after the QApplication, crashed the process on Windows
    (0xC0000409, and 0xC0000005 when widgets were deleted by hand): every test passed, yet the run failed."""
    import os
    import sys

    code = getattr(config, "_pixe11_exit", None)
    if code is None or os.environ.get("PIXE11_NORMAL_EXIT"):
        return
    sys.stdout.flush()
    sys.stderr.flush()
    if sys.platform == "win32":
        # os._exit still runs every DLL's detach handler (ExitProcess), and Qt's crashed there on CI with
        # 0xC0000005; TerminateProcess skips them.
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), code)
    os._exit(code)
