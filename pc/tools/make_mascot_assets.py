"""Build every logo/icon/mascot asset of the PC and phone apps from the sources in art/logo and art/mascot.

    uv run python tools/make_mascot_assets.py        (from pc/)

Sources:
- art/logo/master-white.svg, master-black.svg: THE LOGO, "One Pixel" (since 2026-12-23, the user's choice): a rounded
  pixel with one slot that makes two ears, and two eye cuts. Don't redraw it: only scale it and set its colour.
  Every icon is the white mark on a cobalt tile (`tile`), or the bare mark where Android wants one colour
- art/mascot/one-pixel: the app's mascot, the One Pixel character in cobalt vinyl (since 2026-12-25, the user's choice)
  - figure.png: full body, transparent, for empty states (cut out by site/tools/cut_mascot.py)
  - portrait.png: in a dark studio, the live picture of the README screenshots (pc/tools/screenshots.py)
- art/mascot, the other files: the black bunny, the mascot before, and the earlier logos. Kept, not built

Writes:
- pc/phonecam/assets: pixe11-icon.png (top-left logo), pixe11-mark.png (small mark), pixe11.ico (window, exe and
  shortcuts, 16-256 px), mascot-figure.png (transparent, for empty states)
- android res: launcher foreground/monochrome per density, the in-app mark, the notification icon and
  the mascot figure
"""
from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "art" / "mascot" / "one-pixel"
LOGO = ROOT / "art" / "logo" / "master-white.svg"
COBALT = "#2057D4"  # the brand colour; the logo keeps it whatever accent the user picks
PC_ASSETS = ROOT / "pc" / "phonecam" / "assets"
RES = ROOT / "android" / "app" / "src" / "main" / "res"
DENSITIES = {"mdpi": 1.0, "hdpi": 1.5, "xhdpi": 2.0, "xxhdpi": 3.0, "xxxhdpi": 4.0}


def mark(size: int, frac: float, snap: bool = False) -> QImage:
    """The white mark on transparent; its 200-unit box fills `frac` of the side. `snap` moves it by less than a
    pixel so that the slot (left edge x=110) and the base (y=190) start on a whole pixel: sharp at small sizes."""
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    box = size * frac
    x = y = (size - box) / 2
    if snap:
        slot, base = x + box * 110 / 200, y + box * 190 / 200
        x += round(slot) - slot
        y += round(base) - base
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(str(LOGO)).render(p, QRectF(x, y, box, box))
    p.end()
    return img


def tile(size: int, frac: float | None = None, rounded: bool = True) -> QImage:
    """The logo on its cobalt tile. The mark is larger on small tiles, so the slot and the eyes stay open at 16 px."""
    frac = frac or (0.9 if size <= 24 else 0.8 if size <= 48 else 620 / 1024)
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(COBALT))
    r = size * 0.22 if rounded else 0
    p.drawRoundedRect(QRectF(0, 0, size, size), r, r)
    p.drawImage(0, 0, mark(size, frac, snap=size <= 48))
    p.end()
    return img


def save(img: QImage, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(path)):
        sys.exit(f"cannot write {path}")
    print(f"  {path.relative_to(ROOT)}  {img.width()}x{img.height()}")


def png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(data)


def write_ico(images: list[QImage], path: Path) -> None:
    """A multi-size .ico with PNG-compressed entries (Windows Vista+)."""
    blobs = [png_bytes(i) for i in images]
    out = io.BytesIO()
    out.write(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for img, blob in zip(images, blobs):
        w = img.width() if img.width() < 256 else 0
        out.write(struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(blob), offset))
        offset += len(blob)
    for blob in blobs:
        out.write(blob)
    path.write_bytes(out.getvalue())
    print(f"  {path.relative_to(ROOT)}  {', '.join(str(i.width()) for i in images)}")


def main() -> None:
    QGuiApplication.instance() or QGuiApplication([])
    if not QSvgRenderer(str(LOGO)).isValid():
        sys.exit(f"cannot read {LOGO}")
    figure = QImage(str(ART / "figure.png"))
    if figure.isNull():
        sys.exit(f"cannot read {ART / 'figure.png'}")

    print("PC")
    save(tile(256), PC_ASSETS / "pixe11-icon.png")
    save(tile(112, 0.8), PC_ASSETS / "pixe11-mark.png")  # shown at 28 px
    fig = figure.scaledToHeight(480, Qt.TransformationMode.SmoothTransformation)
    save(fig, PC_ASSETS / "mascot-figure.png")
    write_ico([tile(s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)], PC_ASSETS / "pixe11.ico")

    print("Android")
    for d, k in DENSITIES.items():
        s = round(108 * k)
        # adaptive icon: 108 dp canvas on @color/launcher_bg (cobalt); the mark's 200-unit box is 52 dp, so all of
        # it stays inside the 66 dp safe circle
        launcher = mark(s, 52 / 108)
        save(launcher, RES / f"mipmap-{d}" / "ic_launcher_foreground.png")
        save(launcher, RES / f"mipmap-{d}" / "ic_launcher_monochrome.png")  # themed icons use only its alpha
        # status bar icon: white on transparent, 24 dp
        save(mark(round(24 * k), 1.0, snap=True), RES / f"drawable-{d}" / "ic_notification.png")
    save(tile(192), RES / "drawable-nodpi" / "ic_pixe11_logo.png")
    save(fig.scaledToHeight(360, Qt.TransformationMode.SmoothTransformation),
         RES / "drawable-nodpi" / "mascot_figure.png")


if __name__ == "__main__":
    main()
