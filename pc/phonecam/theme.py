"""Epoch design tokens and the one Qt stylesheet built from them (dark or light, any accent).

Every colour, size and font the PC window uses comes from here; widgets opt into variants with
dynamic properties (`mono`, `role`, `segment`) that the stylesheet selects on.
Source of truth: Epoch `src/styles/tokens.css`.
"""
from __future__ import annotations

import logging
from pathlib import Path

import weakref

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QWidget

log = logging.getLogger(__name__)

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"  # logo PNGs (eyex1-icon, eyex1-mark)
ICONS_DIR = ASSETS_DIR / "icons"  # neon section icons drawn in Affinity (art/icons): white + glow on alpha

DEFAULT_ACCENT = "#f5332c"
THEMES = ("dark", "light")
PALETTES = {
    "dark": {
        "bg": "#000000",
        "surface": "#0f0f0e",
        "raised": "#1b1b19",
        "raised_hover": "#262623",
        "raised_selected": "#34342f",
        "border": "rgba(204, 200, 185, 0.14)",
        "border_strong": "rgba(204, 200, 185, 0.28)",
        "text": "#e8e5da",
        "text_2": "#a8a597",
        "text_3": "#8a877b",
        "success": "#7fae84",
        "danger": "#f5332c",  # always red, whatever the accent
        "tab": "#e8e5da",
        "tab_hover": "#ffffff",
        "on_tab": "#000000",
        "primary": "#e8e5da",
        "primary_hover": "#ffffff",
        "on_primary": "#000000",
    },
    "light": {
        "bg": "#f4f3ee",
        "surface": "#ffffff",
        "raised": "#ebe9e1",
        "raised_hover": "#e0ded4",
        "raised_selected": "#d3d0c4",
        "border": "rgba(40, 38, 30, 0.14)",
        "border_strong": "rgba(40, 38, 30, 0.30)",
        "text": "#1b1b19",
        "text_2": "#55534a",
        "text_3": "#6f6c61",
        "success": "#3f7a46",
        "danger": "#d42a24",
        "tab": "#1b1b19",
        "tab_hover": "#000000",
        "on_tab": "#ffffff",
        "primary": "#1b1b19",
        "primary_hover": "#000000",
        "on_primary": "#ffffff",
    },
}
COLORS: dict[str, str] = {}  # the live tokens: a palette plus "accent" / "on_accent" (set_theme)
RADIUS = {"control": 8, "card": 12, "sheet": 16}
SPACE = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 20, "xxl": 24}
TEXT = {"small": 12, "body": 14, "large": 16, "title": 20, "display": 28}
MOTION = {"press": 150, "enter": 200}  # ms; one curve (OutCubic)
SANS = "Geist"
MONO = "Geist Mono"


def on_colour(colour: str) -> str:
    """Black or white, whichever reads better on `colour` (WCAG relative luminance)."""
    c = QColor(colour)

    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())
    # contrast with black (lum+0.05)/0.05 equals contrast with white 1.05/(lum+0.05) at lum ~0.179
    return "#000000" if lum > 0.179 else "#ffffff"


def normalise_accent(colour: str | None) -> str:
    """`colour` as #rrggbb, or the default red when it isn't a valid colour."""
    c = QColor(colour or "")
    return c.name() if c.isValid() else DEFAULT_ACCENT


def set_theme(mode: str = "dark", accent: str | None = None) -> None:
    """Switch the live tokens to the `mode` palette ("dark"/"light") with `accent` (#rrggbb).
    Re-apply the stylesheet afterwards (`restyle`)."""
    mode = mode if mode in PALETTES else "dark"
    accent = normalise_accent(accent)
    COLORS.clear()
    COLORS.update(PALETTES[mode])
    COLORS["accent"] = accent
    COLORS["on_accent"] = on_colour(accent)
    COLORS["mode"] = mode


def current_mode() -> str:
    return COLORS["mode"]


set_theme()


# -- accent art: icons, the logo's X1X and neon glows follow the accent -------------------------

def tinted_icon(name: str, colour: str | None = None, size: int = 20, ratio: float = 2.0) -> QPixmap:
    """Section icon `name` (assets/icons) in `colour` (default: the accent), glow included,
    `size` px on screen (drawn at `ratio`x for HiDPI). A null pixmap when the file is missing."""
    src = QImage(str(ICONS_DIR / f"{name}.png"))
    if src.isNull():
        return QPixmap()
    px = int(size * ratio)
    img = src.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)  # keep alpha, take the colour
    p.fillRect(img.rect(), QColor(colour or COLORS["accent"]))
    p.end()
    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(ratio)
    return pix


def accent_logo(path: Path, colour: str | None = None) -> QImage:
    """The logo with its red "X1X" recoloured to `colour` (default: the accent); white and black kept."""
    img = QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
    if img.isNull():
        return img
    a = np.array(img.constBits(), np.uint8).reshape(img.height(), img.width(), 4).copy()
    r, g, b = (a[..., i].astype(np.int32) for i in range(3))
    red = np.clip(r - np.maximum(g, b), 0, 255)  # how red a pixel is (0 for white, black, grey)
    if red.any():
        c = QColor(colour or COLORS["accent"])
        k = red / 255.0
        grey = np.minimum(g, b)  # the white/grey part of an anti-aliased edge
        for i, v in enumerate((c.red(), c.green(), c.blue())):
            a[..., i] = np.clip(grey + k * (v - grey), 0, 255).astype(np.uint8) * (red > 0) + a[..., i] * (red == 0)
    out = QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format.Format_RGBA8888)
    return out.copy()


_glows: "weakref.WeakSet[QGraphicsDropShadowEffect]" = weakref.WeakSet()


def glow(widget: QWidget, radius: float = 18, strength: int = 200) -> QWidget:
    """A neon glow in the accent around `widget` (a zero-offset coloured shadow); follows the accent."""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setOffset(0, 0)
    effect.setBlurRadius(radius)
    effect.setProperty("strength", strength)
    _paint_glow(effect)
    widget.setGraphicsEffect(effect)
    _glows.add(effect)
    return widget


def _paint_glow(effect: QGraphicsDropShadowEffect) -> None:
    c = QColor(COLORS["accent"])
    c.setAlpha(int(effect.property("strength") or 200))
    effect.setColor(c)


def qcolor(name: str) -> QColor:
    """A token colour as a QColor, for code that paints (e.g. the preview background)."""
    return QColor(COLORS[name])


def load_fonts() -> bool:
    """Register the bundled Geist TTFs with Qt (from source and from the PyInstaller build).
    Returns False if any is missing; the stylesheet then falls back to the system fonts."""
    ok = True
    for path in sorted(FONTS_DIR.glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(path)) < 0:
            log.warning("could not load font %s", path)
            ok = False
    if not any(FONTS_DIR.glob("*.ttf")):
        log.warning("no fonts in %s", FONTS_DIR)
        ok = False
    elif ok:
        log.info("fonts loaded from %s", FONTS_DIR)
    return ok


def set_props(widget: QWidget, **props: object) -> QWidget:
    """Set dynamic properties the stylesheet selects on and re-polish the widget."""
    for key, value in props.items():
        widget.setProperty(key, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    return widget


def mono(widget: QWidget) -> QWidget:
    """Numbers, addresses, codes: Geist Mono."""
    return set_props(widget, mono=True)


def stylesheet() -> str:
    c, r, s, t = COLORS, RADIUS, SPACE, TEXT
    return f"""
* {{
    font-family: "{SANS}";
    font-size: {t["body"]}px;
    color: {c["text"]};
}}
QMainWindow, QWidget#central, QScrollArea, QScrollArea > QWidget > QWidget {{
    background: {c["bg"]};
}}
QScrollArea {{ border: none; }}
*[mono="true"] {{ font-family: "{MONO}"; }}

/* cards with an index tab */
QPushButton[role="tab"] {{
    font-family: "{MONO}";
    font-size: {t["small"]}px;
    font-weight: 500;
    color: {c["accent"]};
    background: {c["surface"]};
    border: 1px solid {c["accent"]};
    border-radius: 0;
    border-top-left-radius: {r["control"]}px;
    border-top-right-radius: {r["control"]}px;
    padding: 2px {s["m"]}px;
    min-height: 0;
}}
QPushButton[role="tab"][expanded="false"] {{ border-radius: {r["control"]}px; }}
QPushButton[role="tab"]:hover {{ background: {c["raised"]}; }}
QPushButton[role="tab"]:focus {{ text-decoration: underline; }}
QFrame[role="card"] {{
    background: {c["surface"]};
    border: 1px solid {c["border"]};
    border-radius: {r["card"]}px;
}}
QFrame[role="card"] QLabel {{ background: transparent; color: {c["text_2"]}; }}
QFrame[role="card"] QLabel[mono="true"], QFrame[role="card"] QLabel[role="title"] {{ color: {c["text"]}; }}
QLabel[role="title"] {{ font-size: {t["large"]}px; font-weight: 500; color: {c["accent"]}; }}
QFrame[role="card"] QLabel[role="title"] {{ color: {c["accent"]}; }}
QLabel[role="section"], QFrame[role="card"] QLabel[role="section"] {{ color: {c["accent"]}; font-weight: 500; }}
QLabel[role="value"], QFrame[role="card"] QLabel[role="value"] {{ color: {c["accent"]}; }}
QLabel[role="secondary"] {{ color: {c["text_2"]}; }}
QLabel[role="error"], QFrame[role="card"] QLabel[role="error"] {{ color: {c["danger"]}; }}
QLabel[role="hint"] {{ color: {c["text_3"]}; }}
QLabel[role="brand"] {{ font-size: {t["title"]}px; font-weight: 600; color: {c["accent"]}; }}

/* buttons */
QPushButton {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["s"]}px {s["l"]}px;
    min-height: 20px;
    font-weight: 500;
}}
QPushButton:hover {{ background: {c["raised_hover"]}; }}
QPushButton:pressed {{ background: {c["raised_selected"]}; }}
QPushButton:focus {{ border-color: {c["accent"]}; }}
QPushButton:disabled {{ color: {c["text_3"]}; background: {c["surface"]}; }}
QPushButton[role="primary"] {{
    background: {c["primary"]};
    color: {c["on_primary"]};
    border-color: {c["primary"]};
}}
QPushButton[role="primary"]:hover {{ background: {c["primary_hover"]}; border-color: {c["primary_hover"]}; }}
QPushButton[role="primary"]:disabled {{ background: {c["raised"]}; color: {c["text_3"]}; border-color: {c["border"]}; }}

/* segmented control: raised track, selected segment raised lighter */
QFrame[role="segmented"] {{
    background: {c["raised"]};
    border-radius: {r["control"]}px;
}}
QPushButton[segment="true"] {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: {s["xs"]}px {s["s"]}px;
    color: {c["text_2"]};
    font-weight: 400;
}}
QPushButton[segment="true"]:hover {{ color: {c["text"]}; }}
QPushButton[segment="true"]:checked {{
    background: {c["raised_selected"]};
    color: {c["text"]};
    border-color: {c["border_strong"]};
}}
QPushButton[segment="true"]:focus {{ border-color: {c["accent"]}; }}
QPushButton[segment="true"]:disabled {{ color: {c["text_3"]}; }}
QPushButton[segment="true"]:checked:disabled {{ background: {c["raised_hover"]}; }}

/* inputs */
QLineEdit, QComboBox, QSpinBox {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["xs"]}px {s["s"]}px;
    min-height: 22px;
    selection-background-color: {c["accent"]};
    selection-color: {c["on_accent"]};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {c["accent"]}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {c["text_3"]}; background: {c["surface"]}; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    selection-background-color: {c["raised_selected"]};
    selection-color: {c["text"]};
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: none; background: transparent; }}

QCheckBox {{ spacing: {s["s"]}px; background: transparent; }}
QCheckBox:disabled {{ color: {c["text_3"]}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {c["border_strong"]};
    border-radius: 4px;
    background: {c["raised"]};
}}
QCheckBox::indicator:checked {{ background: {c["accent"]}; border-color: {c["accent"]}; }}
QCheckBox::indicator:checked:disabled {{ background: {c["text_3"]}; border-color: {c["text_3"]}; }}
QCheckBox::indicator:focus {{ border-color: {c["accent"]}; }}

QSlider::groove:horizontal {{ height: 4px; background: {c["raised_selected"]}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {c["accent"]}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    width: 14px; height: 14px; margin: -7px 0;  /* 18 px with the border, centred on the 4 px groove */
    background: {c["accent"]};
    border: 2px solid {c["text"]};
    border-radius: 9px;
}}
QSlider::handle:horizontal:focus, QSlider::handle:horizontal:hover {{ background: {c["text"]}; border-color: {c["accent"]}; }}
QSlider::sub-page:horizontal:disabled {{ background: {c["raised_hover"]}; }}
QSlider::handle:horizontal:disabled {{ background: {c["text_3"]}; }}

QListWidget {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["xs"]}px;
    outline: none;
}}
QListWidget::item {{ padding: {s["s"]}px; border-radius: 6px; }}
QListWidget::item:hover {{ background: {c["raised_hover"]}; }}
QListWidget::item:selected {{ background: {c["raised_selected"]}; color: {c["text"]}; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c["raised_selected"]}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QStatusBar {{ background: {c["surface"]}; border-top: 1px solid {c["border"]}; }}
QStatusBar QLabel {{ font-family: "{MONO}"; color: {c["text_2"]}; padding: 0 {s["s"]}px; }}
QStatusBar::item {{ border: none; }}
QPushButton[role="icon"] {{ padding: 0; min-height: 0; }}
QToolTip {{ background: {c["raised"]}; color: {c["text"]}; border: 1px solid {c["border"]}; }}
"""


def apply(app: QApplication) -> None:
    """Load the fonts and install the stylesheet on the whole application."""
    load_fonts()
    app.setStyle("Fusion")  # the native Windows style ignores parts of a stylesheet
    app.setStyleSheet(stylesheet())


def restyle(mode: str, accent: str | None) -> None:
    """Switch theme and accent live: new tokens, then the stylesheet re-applied to the whole app
    (Qt re-polishes every widget). Widgets that paint with `qcolor` need an `update()`."""
    set_theme(mode, accent)
    for effect in list(_glows):
        _paint_glow(effect)
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(stylesheet())
