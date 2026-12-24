"""Take the website's pictures of the PC app, with the One Pixel mascot as the live picture.

    cd pc
    uv run --with pillow python ../site/tools/shoot_app.py

The same set-up as pc/tools/screenshots.py: no phone, no GPU, a throwaway settings file.
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pc"))

from tools import screenshots as s  # noqa: E402  (sets Qt's environment before Qt loads)

from PIL import Image  # noqa: E402

PICTURE = ROOT / "logo-dna" / "pixe11" / "Assets" / "Cobalt Blue Mascot, Moody Studio Portrait.png"


def main() -> None:
    app = s.QApplication([sys.argv[0]])
    app.setOrganizationName("PhoneCam")
    app.setApplicationName("Pixe11")
    s.theme.apply(app)
    with tempfile.TemporaryDirectory() as tmp:
        picture = Path(tmp) / "pixe11.png"
        picture.write_bytes(PICTURE.read_bytes())
        for mode in ("dark", "light"):
            settings = s.QSettings(str(Path(tmp) / f"{mode}.ini"), s.QSettings.Format.IniFormat)
            for key, value in (("ui/theme", mode), ("source/mode", "image"), ("source/image", str(picture)),
                               ("look/key", "portra400"), ("vcam/enabled", False)):
                settings.setValue(key, value)
            win = s.MainWindow(browser_factory=s._NoBrowser, settings=settings, presets_dir=Path(tmp) / "presets")
            win.resize(1600, 900)
            win.show()
            win._connect()
            end = time.monotonic() + 4  # frames, the colour bake and the cross-fade settle
            while time.monotonic() < end:
                app.processEvents()
                time.sleep(0.02)
            shot = Path(tmp) / f"{mode}.png"
            win.grab().save(str(shot))
            win.close()
            app.processEvents()
            Image.open(shot).convert("RGB").resize((2000, 1125), Image.LANCZOS).save(
                ROOT / "site" / "public" / "img" / f"app-{mode}.webp", quality=84, method=6)


if __name__ == "__main__":
    main()
