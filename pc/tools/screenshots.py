"""Renders the README screenshots of the PC app without a phone or a GPU: idle in Midnight and Light, and
"live": the mascot render (art/mascot/one-pixel/portrait.png) as a Media source through a film look, and the
right-hand panel at card 06 Effects in its Simple view (effects.png). Then card 01 with a phone on a USB cable
and one on Wi-Fi (usb.png), and the one-click update bar (update.png).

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

from phonecam import audio, pipeline, tether, theme  # noqa: E402
from phonecam.ui import MainWindow  # noqa: E402

# Card 02 names the mic found on this PC; render the set-up the README describes (VB-Cable installed, the mic
# renamed by rename_mic.ps1) so the shots don't depend on the machine they are taken on.
audio.cable_present = lambda *a, **k: True
audio.mic_name = lambda: "Pixe11 Microphone (VB-Audio Virtual Cable)"

pipeline.PREVIEW_MAX_W = 1920  # the preview at full output width, not the app's 960 px cap

tether.ENABLED = False  # no look at this PC's network adapters while rendering

LIVE_PICTURE = Path(__file__).resolve().parents[2] / "art" / "mascot" / "one-pixel" / "portrait.png"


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


class _NoUsb(_NoBrowser):
    """Stands in for the adb watcher: no adb runs while rendering."""

    def set_enabled(self, enabled):
        pass

    def poll_now(self):
        pass


def _shoot_usb_and_update(app, tmp: str, out: Path) -> None:
    from phonecam import updates, usb
    from phonecam.discovery import FoundPhone
    from phonecam.widgets import Card

    settings = QSettings(str(Path(tmp) / "usb.ini"), QSettings.Format.IniFormat)
    settings.setValue("ui/theme", "dark")
    win = MainWindow(browser_factory=_NoBrowser, settings=settings, presets_dir=Path(tmp) / "presets",
                     usb_factory=_NoUsb)
    win.resize(1600, 900)
    win.show()
    win._on_usb_phones([usb.UsbPhone("q8rcin5h", "Redmi Note 8 Pro", "device", 52452),
                        usb.UsbPhone("R5CY21", "SM-S938B", "unauthorized", None)])
    win._on_phones([FoundPhone("Galaxy S25 Ultra", "192.168.1.42", 4747)])
    win.phone_list.setCurrentRow(0)
    win._on_phone_clicked(win.phone_list.item(0))
    win.code_edit.setText("4821")
    win.update_bar.set_one_click(True)
    win.update_bar.show_release(updates.Release("0.6.0", "", updates.RELEASES_URL, updates.RELEASES_URL))
    for _ in range(20):
        app.processEvents()
    card = next(c for c in win.findChildren(Card) if c.index == 1)
    for name, widget in (("usb.png", card), ("update.png", win.update_bar)):
        widget.grab().save(str(out / name))
        print(out / name)
    win.close()
    app.processEvents()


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
        _shoot_usb_and_update(app, tmp, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
