"""Renders the README screenshots of the PC app without a phone or a GPU: idle in Midnight and Light, and
"live": the mascot render (art/mascot/figure-plush.png) as a Media source through a film look, and the
right-hand panel at card 06 Effects in its Simple view (effects.png).

    uv run python -m tools.screenshots [OUT_DIR]    (from pc/; default: docs/screenshots)

Runs on Qt's offscreen platform with a throwaway settings file, so your own settings are not touched."""
from __future__ import annotations

import os
import sys
import time
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PIXE11_NO_GPU", "1")
os.environ.setdefault("QT_SCALE_FACTOR", "2")  # 3200x1800 grabs: sharp on high-DPI screens and in the README

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from phonecam import audio, pipeline, theme  # noqa: E402
from phonecam.ui import MainWindow  # noqa: E402

# Card 02 names the mic found on this PC; render the set-up the README describes (VB-Cable installed, the mic
# renamed by rename_mic.ps1) so the shots don't depend on the machine they are taken on.
audio.cable_present = lambda *a, **k: True
audio.mic_name = lambda: "Pixe11 Microphone (VB-Audio Virtual Cable)"

pipeline.PREVIEW_MAX_W = 1920  # the preview at full output width, not the app's 960 px cap

LIVE_PICTURE = Path(__file__).resolve().parents[2] / "art" / "mascot" / "figure-plush.png"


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
        for mode, name, live in (("dark", "midnight.png", False), ("light", "light.png", False),
                                 ("dark", "live.png", True)):
            settings = QSettings(str(Path(tmp) / f"{name}.ini"), QSettings.Format.IniFormat)
            settings.setValue("ui/theme", mode)
            if live:
                settings.setValue("source/mode", "image")
                settings.setValue("source/image", str(LIVE_PICTURE))
                settings.setValue("look/key", "portra400")
                settings.setValue("vcam/enabled", False)  # render only: don't open the real camera
            win = MainWindow(browser_factory=_NoBrowser, settings=settings, presets_dir=Path(tmp) / "presets")
            win.resize(1600, 900)
            win.show()
            for _ in range(20):
                app.processEvents()
            if live:
                win._connect()
                end = time.monotonic() + 4  # frames, the colour bake and the cross-fade settle
                while time.monotonic() < end:
                    app.processEvents()
                    time.sleep(0.02)
            win.grab().save(str(out / name))
            print(out / name)
            if live:  # the Effects card, Simple view: the panel scrolled to it
                from phonecam.widgets import Card

                card = next(c for c in win.controls.findChildren(Card) if c.index == 6)
                scroll = win._controls_scroll
                scroll.verticalScrollBar().setValue(card.y() - 8)
                for _ in range(10):
                    app.processEvents()
                scroll.grab().save(str(out / "effects.png"))
                print(out / "effects.png")
            win.close()
            app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
