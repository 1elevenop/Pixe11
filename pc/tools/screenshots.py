"""Renders the README screenshots of the PC app (idle, Midnight and Light) without a phone or a GPU.

    uv run python -m tools.screenshots [OUT_DIR]    (from pc/; default: docs/screenshots)

Runs on Qt's offscreen platform with a throwaway settings file, so your own settings are not touched."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("EYEX1_NO_GPU", "1")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from phonecam import theme  # noqa: E402
from phonecam.ui import MainWindow  # noqa: E402


class _NoBrowser:
    """Stands in for mDNS discovery: no network traffic while rendering."""

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "docs" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([sys.argv[0]])
    app.setOrganizationName("PhoneCam")
    app.setApplicationName("Pixe11")
    theme.apply(app)
    with tempfile.TemporaryDirectory() as tmp:
        for mode, name in (("dark", "midnight.png"), ("light", "light.png")):
            settings = QSettings(str(Path(tmp) / f"{mode}.ini"), QSettings.Format.IniFormat)
            settings.setValue("ui/theme", mode)
            win = MainWindow(browser_factory=_NoBrowser, settings=settings, presets_dir=Path(tmp) / "presets")
            win.resize(1600, 900)
            win.show()
            for _ in range(20):
                app.processEvents()
            win.grab().save(str(out / name))
            print(out / name)
            win.close()
            app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
