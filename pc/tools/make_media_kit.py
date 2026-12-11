"""Builds the press/media kit in docs/media-kit from the logo, the design tokens and the screenshots.

    uv run python -m tools.make_media_kit        (from pc/; run `-m tools.screenshots` first for fresh PC shots)

Everything is drawn with Qt from the same sources the apps use, so the kit cannot drift from them:
- logos and icons from art/mascot/bunny-logo.png (and the app icon built by make_mascot_assets.py)
- colours from theme.PALETTES and theme.DEFAULT_ACCENT, type in the bundled Geist / Geist Mono
- screenshots from docs/screenshots (PC: tools/screenshots.py; phone: adb, pairing code masked)

Writes logo/, icons/, brand/ and social/ under docs/media-kit; docs/media-kit/README.md is written by hand.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QImage, QPainter, QPainterPath,  # noqa: E402
                           QPen, QRadialGradient)
from PySide6.QtWidgets import QApplication  # noqa: E402

from phonecam import theme  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "media-kit"
SHOTS = ROOT / "docs" / "screenshots"
LOGO = ROOT / "art" / "mascot" / "bunny-logo.png"
ASSETS = ROOT / "pc" / "phonecam" / "assets"
TAGLINE = "Phone → PC camera"
PITCH = "Your Android phone as a Windows webcam and mic, over Wi-Fi."


def qc(token: str, alpha: float | None = None) -> QColor:
    """A theme token ("#rrggbb" or "rgba(r, g, b, a)") as a QColor, optionally at another alpha."""
    if token.startswith("rgba"):
        r, g, b, a = (float(v) for v in token[5:-1].split(","))
        col = QColor(int(r), int(g), int(b))
        col.setAlphaF(a)
    else:
        col = QColor(token)
    if alpha is not None:
        col.setAlphaF(alpha)
    return col


def font(family: str, px: float, weight: QFont.Weight = QFont.Weight.Normal, tracking: float = 100.0) -> QFont:
    f = QFont(family)
    f.setPixelSize(round(px))
    f.setWeight(weight)
    f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, tracking)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def canvas(w: int, h: int, bg: str | None) -> tuple[QImage, QPainter]:
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(bg) if bg else Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                     | QPainter.RenderHint.TextAntialiasing)
    return img, p


def dot_grid(p: QPainter, w: int, h: int, colour: str, step: int = 24, r: float = 1.1) -> None:
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(qc(colour))
    for y in range(step // 2, h, step):
        for x in range(step // 2, w, step):
            p.drawEllipse(QPointF(x, y), r, r)
    p.restore()


def tile(p: QPainter, logo: QImage, rect: QRectF, radius_frac: float = 0.22) -> None:
    """The bunny on its black tile with rounded corners (the app icon shape)."""
    path = QPainterPath()
    path.addRoundedRect(rect, rect.width() * radius_frac, rect.width() * radius_frac)
    p.save()
    p.setClipPath(path)
    p.fillRect(rect, QColor("#000000"))
    p.drawImage(rect, logo)
    p.restore()


def save(img: QImage, p: QPainter, rel: str) -> None:
    p.end()
    path = OUT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), quality=90 if path.suffix == ".jpg" else -1)  # PNG: default compression
    print(path.relative_to(ROOT))


def lockup(logo: QImage, mode: str) -> None:
    """Mark + wordmark + tagline, on the Midnight or Light background."""
    c = theme.PALETTES[mode]
    img, p = canvas(1600, 480, c["bg"])
    tile(p, logo, QRectF(120, 100, 280, 280))
    p.setPen(QColor(c["text"]))
    p.setFont(font(theme.SANS, 168, QFont.Weight.Medium, 97))
    p.drawText(QRectF(460, 92, 1100, 200), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "Pixe11")
    p.setPen(QColor(c["text_2"]))
    p.setFont(font(theme.MONO, 34, tracking=112))
    p.drawText(QRectF(468, 300, 1100, 60), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, TAGLINE.upper())
    save(img, p, f"logo/pixe11-lockup-{'midnight' if mode == 'dark' else 'light'}.png")


def mark(logo: QImage) -> None:
    img, p = canvas(1024, 1024, None)
    tile(p, logo, QRectF(0, 0, 1024, 1024))
    save(img, p, "logo/pixe11-mark-rounded.png")
    img, p = canvas(1024, 1024, "#000000")
    p.drawImage(QRectF(0, 0, 1024, 1024), logo)
    save(img, p, "logo/pixe11-mark-square.png")


def icons() -> None:
    (OUT / "icons").mkdir(parents=True, exist_ok=True)
    for src, dst in ((ASSETS / "pixe11.ico", "pixe11.ico"), (ASSETS / "pixe11-icon.png", "pixe11-app-icon.png"),
                     (ASSETS / "mascot-figure.png", "pixe11-mascot-figure.png")):
        shutil.copyfile(src, OUT / "icons" / dst)
        print((OUT / "icons" / dst).relative_to(ROOT))


def palette_sheet() -> None:
    names = [("bg", "Background"), ("surface", "Surface"), ("well", "Preview well"), ("raised", "Raised"),
             ("text", "Ink"), ("text_2", "Ink 2"), ("text_3", "Ink 3"), ("success", "Success"),
             ("warning", "Warning"), ("danger", "Danger")]
    sw, gap, left, top = 128, 16, 64, 150
    img, p = canvas(left * 2 + len(names) * sw + (len(names) - 1) * gap, 760, theme.PALETTES["dark"]["bg"])
    dot_grid(p, img.width(), img.height(), theme.PALETTES["dark"]["grid"])
    ink, ink2 = QColor(theme.PALETTES["dark"]["text"]), QColor(theme.PALETTES["dark"]["text_2"])
    p.setPen(ink)
    p.setFont(font(theme.SANS, 40, QFont.Weight.Medium, 97))
    p.drawText(QRectF(left, 40, 1200, 60), Qt.AlignmentFlag.AlignVCenter, "Pixe11 colour")
    p.setPen(ink2)
    p.setFont(font(theme.MONO, 15, tracking=112))
    p.drawText(QRectF(left, 92, 1600, 30), Qt.AlignmentFlag.AlignVCenter,
               "COBALT IS KEPT FOR WHAT IS LIVE  ·  SOURCE: pc/phonecam/theme.py")
    y = top
    for mode, label in (("dark", "MIDNIGHT"), ("light", "LIGHT")):
        pal = theme.PALETTES[mode]
        p.setPen(ink2)
        p.setFont(font(theme.MONO, 14, tracking=112))
        p.drawText(QRectF(left, y, 400, 24), Qt.AlignmentFlag.AlignVCenter, label)
        for i, (key, name) in enumerate(names):
            x = left + i * (sw + gap)
            r = QRectF(x, y + 34, sw, 120)
            p.setPen(QPen(qc(theme.PALETTES["dark"]["border_strong"]), 1))
            p.setBrush(QColor(pal[key]))
            p.drawRoundedRect(r, 10, 10)
            p.setPen(ink)
            p.setFont(font(theme.SANS, 15, QFont.Weight.Medium))
            p.drawText(QRectF(x, y + 164, sw, 22), Qt.AlignmentFlag.AlignVCenter, name)
            p.setPen(ink2)
            p.setFont(font(theme.MONO, 13))
            p.drawText(QRectF(x, y + 186, sw, 20), Qt.AlignmentFlag.AlignVCenter, pal[key].upper())
        y += 250
    # the accent
    x = left
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.DEFAULT_ACCENT))
    p.drawRoundedRect(QRectF(x, y + 10, sw * 2 + gap, 56), 10, 10)
    p.setPen(QColor(theme.on_colour(theme.DEFAULT_ACCENT)))
    p.setFont(font(theme.MONO, 16, QFont.Weight.Medium, 112))
    p.drawText(QRectF(x + 20, y + 10, 400, 56), Qt.AlignmentFlag.AlignVCenter, f"COBALT  {theme.DEFAULT_ACCENT.upper()}")
    p.setPen(ink2)
    p.setFont(font(theme.SANS, 16))
    p.drawText(QRectF(x + sw * 2 + gap + 24, y + 10, 1000, 56), Qt.AlignmentFlag.AlignVCenter,
               "The one accent: streaming, the active connection, focus. Never decoration.")
    save(img, p, "brand/palette.png")


def type_sheet() -> None:
    c = theme.PALETTES["dark"]
    img, p = canvas(1600, 900, c["bg"])
    dot_grid(p, 1600, 900, c["grid"])
    ink, ink2, ink3 = QColor(c["text"]), QColor(c["text_2"]), QColor(c["text_3"])

    def line(y: float, h: float, f: QFont, colour: QColor, text: str) -> None:
        p.setFont(f)
        p.setPen(colour)
        p.drawText(QRectF(96, y, 1420, h), Qt.AlignmentFlag.AlignVCenter, text)

    line(64, 30, font(theme.MONO, 16, tracking=112), ink2, "TYPE  ·  GEIST AND GEIST MONO (SIL OFL 1.1)")
    line(120, 150, font(theme.SANS, 132, QFont.Weight.Medium, 97), ink, "Pixe11")
    line(290, 60, font(theme.SANS, 44, QFont.Weight.Medium, 99), ink, "Your phone is the camera.")
    line(360, 40, font(theme.SANS, 24), ink2, "Geist: names, titles and controls. Swiss, editorial, quiet.")
    line(450, 30, font(theme.MONO, 16, tracking=112), ink2, "01   SOURCE        02   VIRTUAL CAMERA        03   STREAM")
    line(500, 60, font(theme.MONO, 56, QFont.Weight.Medium, 114), ink, "1080p · 60 fps · 16 Mbit/s")
    line(570, 40, font(theme.MONO, 24), ink2, "Geist Mono: numbers, addresses, codes, states and eyebrows.")
    line(650, 30, font(theme.MONO, 18, tracking=112), ink3, "[ NO SIGNAL ]    phone ··· wi-fi ··· pixe11 ··· camera")
    sizes = "  ".join(f"{k} {v}" for k, v in theme.TEXT.items())
    line(800, 30, font(theme.MONO, 15, tracking=112), ink3, f"SCALE (PX):  {sizes.upper()}")
    save(img, p, "brand/type.png")


def framed(p: QPainter, shot: QImage, rect: QRectF, border: QColor, radius: float = 14) -> None:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    shot = shot.scaled(round(rect.width() * 2), round(rect.height() * 2), Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)  # smooth, at the 2x canvas
    p.save()
    p.setClipPath(path)
    p.drawImage(rect, shot)
    p.restore()
    p.setPen(QPen(border, 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, radius, radius)


def social(logo: QImage) -> None:
    """1280x640 GitHub social preview (plus a 2560x1280 copy for the README), laid out in 1280x640 units.
    Keeps the text inside a 64 px margin (GitHub crops the edges)."""
    c = theme.PALETTES["dark"]
    img, p = canvas(2560, 1280, c["bg"])
    p.scale(2, 2)
    dot_grid(p, 1280, 640, c["grid"])
    glow = QRadialGradient(QPointF(900, 300), 520)  # cobalt light behind the apps: they are what is live
    glow.setColorAt(0, qc(theme.DEFAULT_ACCENT, 0.22))
    glow.setColorAt(1, qc(theme.DEFAULT_ACCENT, 0.0))
    p.fillRect(QRectF(0, 0, 1280, 640), glow)
    tile(p, logo, QRectF(72, 84, 112, 112))
    p.setPen(QColor(c["text"]))
    p.setFont(font(theme.SANS, 92, QFont.Weight.Medium, 97))
    p.drawText(QRectF(68, 222, 600, 110), Qt.AlignmentFlag.AlignVCenter, "Pixe11")
    p.setPen(QColor(c["text_2"]))
    p.setFont(font(theme.MONO, 17, tracking=112))
    p.drawText(QRectF(74, 330, 560, 30), Qt.AlignmentFlag.AlignVCenter, TAGLINE.upper())
    p.setPen(QColor(c["text"]))
    p.setFont(font(theme.SANS, 25))
    p.drawText(QRectF(74, 378, 470, 110), Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap, PITCH)
    # chips
    x = 74.0
    p.setFont(font(theme.MONO, 13, tracking=112))
    for i, chip in enumerate(("ANDROID", "WINDOWS", "OPEN SOURCE")):
        w = p.fontMetrics().horizontalAdvance(chip) + 28
        r = QRectF(x, 516, w, 34)
        p.setPen(QPen(QColor(theme.DEFAULT_ACCENT) if i == 0 else qc(c["border_strong"], 0.30), 1.2))
        p.setBrush(QColor(theme.rgba(theme.DEFAULT_ACCENT, 0.16)) if i == 0 else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 8, 8)
        p.setPen(QColor(c["text"]))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, chip)
        x += w + 10
    # screenshots: the PC app with a live look, the phone app over its corner
    live = QImage(str(SHOTS / "live.png"))
    phone = QImage(str(SHOTS / "phone-midnight.png"))
    pc_rect = QRectF(588, 92, 640, 360)
    framed(p, live, pc_rect, qc(c["border_strong"], 0.22))
    ph_w = 400
    ph_rect = QRectF(548, 640 - 72 - ph_w * phone.height() / phone.width(), ph_w, ph_w * phone.height() / phone.width())
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 120))
    p.drawRoundedRect(ph_rect.translated(0, 10), 18, 18)
    framed(p, phone, ph_rect, qc(c["border_strong"], 0.30), 18)
    p.end()
    (OUT / "social").mkdir(parents=True, exist_ok=True)
    img.save(str(OUT / "social" / "social-preview@2x.jpg"), quality=92)  # the README banner
    img.scaled(1280, 640, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation).save(
        str(OUT / "social" / "social-preview.jpg"), quality=92)  # GitHub: under 1 MB
    print("docs/media-kit/social/social-preview.jpg, social-preview@2x.jpg")


def main() -> int:
    app = QApplication(sys.argv[:1])
    for f in sorted((ROOT / "pc" / "phonecam" / "fonts").glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(f))
    theme.set_theme("dark")
    logo = QImage(str(LOGO))
    if logo.isNull():
        raise SystemExit(f"missing {LOGO}")
    mark(logo)
    lockup(logo, "dark")
    lockup(logo, "light")
    icons()
    palette_sheet()
    type_sheet()
    social(logo)
    del app
    return 0


if __name__ == "__main__":
    sys.exit(main())
