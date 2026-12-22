"""Build every logo/icon/mascot asset of the PC and phone apps from the sources in art/mascot.

    uv run python tools/make_mascot_assets.py        (from pc/)

Sources (the user's mascot, 2026-12-04):
- bunny-logo.png: THE LOGO (since 2026-12-04, the user's choice): a black bunny head with a white outline,
  angry eyes and a toothy grin, on black, 1254x1254. Assets are built from it. It has no red, so the
  accent recolour (theme.accent_logo) leaves it as it is
- head-goggles-logo.svg / .webp / .afdesign: the previous logo (red "X1X" goggles), kept, not built
- head-goggles-dark.webp: the first version, ears cut off at the top (not used)
- figure-flat.webp: full-body silhouette with a white outline on black (small mascot art)
- head-goggles-light.webp, figure-plush.png: the 3D plush render, the live picture of the README screenshots (pc/tools/screenshots.py)

Writes:
- pc/phonecam/assets: pixe11-icon.png (window and top-left logo), pixe11-mark.png (small mark), pixe11.ico (exe and shortcuts,
  16-256 px), mascot-figure.png (transparent, for empty states)
- android res: launcher foreground/monochrome per density, the in-app mark, the notification icon and
  the mascot figure
- ios: the app icon (1024 px, square and opaque, as Apple wants; iOS rounds it)
"""
from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPainterPath

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "art" / "mascot"
PC_ASSETS = ROOT / "pc" / "phonecam" / "assets"
RES = ROOT / "android" / "app" / "src" / "main" / "res"
IOS_ICON = ROOT / "ios" / "Pixe11" / "Assets.xcassets" / "AppIcon.appiconset" / "AppIcon.png"
DENSITIES = {"mdpi": 1.0, "hdpi": 1.5, "xhdpi": 2.0, "xxhdpi": 3.0, "xxxhdpi": 4.0}


def load(name: str) -> np.ndarray:
    img = QImage(str(ART / name)).convertToFormat(QImage.Format.Format_RGBA8888)
    if img.isNull():
        sys.exit(f"cannot read {ART / name}")
    return np.array(img.constBits(), dtype=np.uint8).reshape(img.height(), img.width(), 4).copy()


def to_qimage(a: np.ndarray) -> QImage:
    a = np.ascontiguousarray(a)
    return QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()


def scaled(a: np.ndarray, w: int, h: int) -> QImage:
    return to_qimage(a).scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)


def rounded(img: QImage, radius_frac: float = 0.22) -> QImage:
    """`img` clipped to a rounded square (transparent corners)."""
    out = QImage(img.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    r = img.width() * radius_frac
    path.addRoundedRect(QRectF(0, 0, img.width(), img.height()), r, r)
    p.setClipPath(path)
    p.drawImage(0, 0, img)
    p.end()
    return out


def crop(a: np.ndarray, cx: float, cy: float, size: float) -> np.ndarray:
    """A square of `size` (fraction of the width) centred at (cx, cy) (fractions)."""
    h, w = a.shape[:2]
    s = int(size * w)
    x0 = int(cx * w - s / 2)
    y0 = int(cy * h - s / 2)
    x0, y0 = max(0, min(x0, w - s)), max(0, min(y0, h - s))
    return a[y0:y0 + s, x0:x0 + s]


def outside_transparent(a: np.ndarray, dark: int = 90) -> np.ndarray:
    """The dark background connected to the image border made transparent (flood fill), so a figure
    with a light outline keeps its dark body. Edge pixels get partial alpha from their brightness."""
    lum = a[..., :3].max(axis=2)
    dark_mask = lum < dark
    reach = np.zeros_like(dark_mask)
    reach[0, :], reach[-1, :], reach[:, 0], reach[:, -1] = (dark_mask[0, :], dark_mask[-1, :],
                                                             dark_mask[:, 0], dark_mask[:, -1])
    while True:  # grow through dark pixels until nothing changes
        grown = reach.copy()
        grown[1:, :] |= reach[:-1, :]
        grown[:-1, :] |= reach[1:, :]
        grown[:, 1:] |= reach[:, :-1]
        grown[:, :-1] |= reach[:, 1:]
        grown &= dark_mask
        if (grown == reach).all():
            break
        reach = grown
    out = a.copy()
    out[..., 3] = np.where(reach, 0, 255)
    # soften: background-adjacent pixels keep alpha by brightness (the outline's anti-aliasing)
    near = np.zeros_like(reach)
    near[1:, :] |= reach[:-1, :]
    near[:-1, :] |= reach[1:, :]
    near[:, 1:] |= reach[:, :-1]
    near[:, :-1] |= reach[:, 1:]
    edge = near & ~reach
    out[..., 3][edge] = np.clip(lum[edge].astype(int) * 255 // 200, 0, 255)
    out[..., :3][edge] = 255
    return trim(out)


def trim(a: np.ndarray, pad: int = 8) -> np.ndarray:
    ys, xs = np.nonzero(a[..., 3] > 8)
    y0, y1 = max(0, ys.min() - pad), min(a.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(a.shape[1], xs.max() + pad + 1)
    return a[y0:y1, x0:x1]


def light_mask(a: np.ndarray, colour=(255, 255, 255)) -> np.ndarray:
    """Every light or red pixel (lines, teeth, X1X) as `colour`, alpha from brightness; black gone."""
    lum = a[..., :3].max(axis=2).astype(np.int32)
    out = np.zeros_like(a)
    out[..., 0], out[..., 1], out[..., 2] = colour
    out[..., 3] = np.clip((lum - 60) * 255 // 140, 0, 255)
    return out


def pad_square(a: np.ndarray, frac: float) -> np.ndarray:
    """`a` centred in a transparent square whose side is len/frac (so `a` fills `frac` of it)."""
    h, w = a.shape[:2]
    side = int(max(h, w) / frac)
    out = np.zeros((side, side, 4), np.uint8)
    y0, x0 = (side - h) // 2, (side - w) // 2
    out[y0:y0 + h, x0:x0 + w] = a
    return out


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
    full = load("bunny-logo.png")  # 1254x1254; its art spans x 320-933, y 284-986
    # pure grey: the PNG carries colour noise (<= 6 levels) that the accent recolour would pick up as red
    full[..., :3] = full[..., :3].mean(axis=2, keepdims=True).astype(np.uint8)
    head = crop(full, 627 / 1254, 635 / 1254, 780 / 1254)  # the whole head, ears included, small margin
    figure = outside_transparent(load("figure-flat.webp"))
    # small sizes: the face only (eyes x 543-835 y 740-835, grin y 848-937), so it stays readable at 16-32 px
    eyes_grin = np.zeros_like(full)
    eyes_grin[..., 3] = 255
    # without the head's outline, which the crop would cut
    eyes_grin[725:845, 530:845] = full[725:845, 530:845]
    eyes_grin[845:942, 585:800] = full[845:942, 585:800]
    face = crop(eyes_grin, 689 / 1254, 838 / 1254, 360 / 1254)

    print("PC")
    save(rounded(scaled(head, 256, 256)), PC_ASSETS / "pixe11-icon.png")
    save(rounded(scaled(face, 112, 112), 0.2), PC_ASSETS / "pixe11-mark.png")  # small (28 px): the face only
    fig = to_qimage(figure).scaledToHeight(480, Qt.TransformationMode.SmoothTransformation)
    save(fig, PC_ASSETS / "mascot-figure.png")
    ico = [rounded(scaled(face, s, s), 0.18) for s in (16, 24, 32)]
    ico += [rounded(scaled(head, s, s)) for s in (48, 64, 128, 256)]
    write_ico(ico, PC_ASSETS / "pixe11.ico")

    print("Android")
    # adaptive icon: 108 dp canvas; background is black (colour)
    # the head in 60% of the 108 dp canvas, so the ear tips stay inside a round launcher mask
    fg = pad_square(scaled_np(head, 720), 0.60)
    mono = pad_square(scaled_np(light_mask(head), 720), 0.60)
    for d, k in DENSITIES.items():
        s = round(108 * k)
        save(scaled(fg, s, s), RES / f"mipmap-{d}" / "ic_launcher_foreground.png")
        save(scaled(mono, s, s), RES / f"mipmap-{d}" / "ic_launcher_monochrome.png")
        n = round(24 * k)  # status bar icon: white on transparent, 24 dp, face only
        save(scaled(light_mask(face), n, n), RES / f"drawable-{d}" / "ic_notification.png")
    save(rounded(scaled(head, 192, 192)), RES / "drawable-nodpi" / "ic_pixe11_logo.png")
    save(fig.scaledToHeight(360, Qt.TransformationMode.SmoothTransformation),
         RES / "drawable-nodpi" / "mascot_figure.png")

    print("iPhone")
    save(scaled(head, 1024, 1024).convertToFormat(QImage.Format.Format_RGB888), IOS_ICON)


def scaled_np(a: np.ndarray, size: int) -> np.ndarray:
    img = scaled(a, size, size).convertToFormat(QImage.Format.Format_RGBA8888)
    return np.array(img.constBits(), dtype=np.uint8).reshape(size, size, 4).copy()


if __name__ == "__main__":
    main()
