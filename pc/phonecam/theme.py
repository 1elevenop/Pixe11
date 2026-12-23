"""Pixe11 design tokens and the one Qt stylesheet built from them (Midnight or Light, any accent).

Every colour, size and font the PC window uses comes from here; widgets opt into variants with
dynamic properties (`mono`, `role`, `segment`, `tone`) that the stylesheet selects on.

The language: Swiss/editorial typography (Geist + Geist Mono), warm ivory and deep charcoal
surfaces, fine borders, a faint dot grid, Lucide line icons, and cobalt light that is kept for
what is live (streaming, the active connection, focus) rather than spread as decoration.
"""
from __future__ import annotations

import hashlib
import logging
import tempfile
from pathlib import Path

import weakref

import numpy as np
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontDatabase, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QWidget

log = logging.getLogger(__name__)

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"  # logo PNGs (pixe11-icon, pixe11-mark)
ICONS_DIR = ASSETS_DIR / "icons"  # the earlier neon section icons (Affinity, art/icons): fallback only
LUCIDE_DIR = ASSETS_DIR / "lucide"  # Lucide line icons (ISC licence, LICENSE-ISC.txt beside them)
# icon name -> Lucide file: card sections, status bar and the signal path
LUCIDE = {
    "source": "smartphone", "phone": "smartphone", "webcam": "webcam", "image": "image",
    "vcam": "video", "camera": "video", "stream": "radio", "output": "aperture", "looks": "film",
    "effects": "sliders-horizontal", "timer": "timer", "gear": "settings", "engine": "cpu",
    "mic": "mic", "chevron": "chevron-down", "photo": "camera", "folder": "folder", "overlays": "layers",
}

DEFAULT_ACCENT = "#2057d4"  # cobalt
LEGACY_ACCENT = "#f5332c"  # the Epoch-era default red: saved as the accent, it moves to cobalt
THEMES = ("dark", "light")  # "dark" is shown as Midnight
THEME_NAMES = {"dark": "Midnight", "light": "Light"}
PALETTES = {
    "dark": {  # Midnight: deep charcoal, ivory text
        "bg": "#111317",
        "surface": "#17191d",
        "well": "#0b0c0f",  # the preview: deeper than any surface, so the picture leads
        "raised": "#22252b",
        "raised_hover": "#2a2e35",
        "raised_selected": "#343944",
        "border": "rgba(236, 233, 223, 0.08)",
        "border_strong": "rgba(236, 233, 223, 0.18)",
        "shadow": "rgba(0, 0, 0, 0.55)",
        "grid": "rgba(236, 233, 223, 0.06)",
        "text": "#ece9df",
        "text_2": "#a9a69b",
        "text_3": "#85837b",
        "success": "#36b879",
        "warning": "#e3a64d",
        "danger": "#e45d65",  # always red, whatever the accent
        "electric": "#55bdf5",
        "tab": "#a9a69b",
        "tab_hover": "#ece9df",
        "on_tab": "#111317",
        "primary": "#ece9df",
        "primary_hover": "#ffffff",
        "on_primary": "#111317",
    },
    "light": {  # Light: warm ivory paper, charcoal ink
        "bg": "#f6f4ec",
        "surface": "#fffdf7",
        "well": "#e9e6dc",
        "raised": "#efece2",
        "raised_hover": "#e7e3d7",
        "raised_selected": "#dcd7c8",
        "border": "rgba(23, 25, 29, 0.10)",
        "border_strong": "rgba(23, 25, 29, 0.22)",
        "shadow": "rgba(23, 25, 29, 0.10)",
        "grid": "rgba(23, 25, 29, 0.09)",
        "text": "#17191d",
        "text_2": "#4e5058",
        "text_3": "#6b6c72",
        "success": "#1f8a56",
        "warning": "#a8701c",
        "danger": "#c9434c",
        "electric": "#1f8fd0",
        "tab": "#4e5058",
        "tab_hover": "#17191d",
        "on_tab": "#fffdf7",
        "primary": "#17191d",
        "primary_hover": "#000000",
        "on_primary": "#fffdf7",
    },
}
COLORS: dict[str, str] = {}  # the live tokens: a palette plus the accent set (set_theme)
RADIUS = {"control": 8, "card": 12, "sheet": 16}
SPACE = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 20, "xxl": 24}
TEXT = {"micro": 10, "small": 12, "body": 14, "large": 16, "title": 20, "display": 28}
MOTION = {"press": 150, "enter": 200, "flow": 40}  # ms; one curve (OutCubic); flow = signal-path frame
SANS = "Geist"
MONO = "Geist Mono"
TRACKING = {"eyebrow": 112.0, "display": 97.0}  # letter spacing, % of normal


def on_colour(colour: str) -> str:
    """Black or white, whichever reads better on `colour` (WCAG relative luminance)."""
    c = QColor(colour)

    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())
    # contrast with black (lum+0.05)/0.05 equals contrast with white 1.05/(lum+0.05) at lum ~0.179
    return "#000000" if lum > 0.179 else "#ffffff"


def mix(a: str, b: str, t: float) -> str:
    """`a` moved `t` (0..1) of the way to `b`, as #rrggbb."""
    ca, cb = QColor(a), QColor(b)
    return QColor(round(ca.red() + (cb.red() - ca.red()) * t), round(ca.green() + (cb.green() - ca.green()) * t),
                  round(ca.blue() + (cb.blue() - ca.blue()) * t)).name()


def rgba(colour: str, alpha: float) -> str:
    """`colour` at `alpha` (0..1) as a stylesheet rgba()."""
    c = QColor(colour)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.2f})"


def normalise_accent(colour: str | None) -> str:
    """`colour` as #rrggbb, or the default cobalt when it isn't a valid colour."""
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
    # accent as text: lifted toward the ink colour's opposite so small type stays readable
    COLORS["accent_text"] = mix(accent, "#ffffff", 0.38) if mode == "dark" else mix(accent, "#000000", 0.12)
    COLORS["accent_hover"] = mix(accent, "#ffffff", 0.12)
    COLORS["accent_soft"] = rgba(accent, 0.16 if mode == "dark" else 0.10)  # selected fills, focus wash
    COLORS["mode"] = mode


def current_mode() -> str:
    return COLORS["mode"]


set_theme()


# -- accent art: icons, glows and the logo follow the accent ------------------------------------

def _svg_image(path: Path, colour: str, px: int, stroke: float | None = None) -> QImage:
    """A Lucide SVG drawn `px` square in `colour` (`stroke`: line width in the icon's 24-unit grid)."""
    svg = path.read_text(encoding="utf-8").replace("currentColor", QColor(colour).name())
    if stroke is not None:
        svg = svg.replace('stroke-width="2"', f'stroke-width="{stroke:g}"')
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(p, QRectF(0, 0, px, px))
    p.end()
    return img


def tinted_icon(name: str, colour: str | None = None, size: int = 20, ratio: float = 2.0,
                stroke: float | None = 1.75) -> QPixmap:
    """Icon `name` (a Lucide line icon, see LUCIDE; else the older PNG in assets/icons) in `colour`
    (default: the accent), `size` px on screen (drawn at `ratio`x for HiDPI). Null when missing."""
    px = int(size * ratio)
    colour = colour or COLORS["accent"]
    svg = LUCIDE_DIR / f"{LUCIDE.get(name, name)}.svg"
    if svg.is_file():
        img = _svg_image(svg, colour, px, stroke)
    else:
        src = QImage(str(ICONS_DIR / f"{name}.png"))
        if src.isNull():
            return QPixmap()
        img = src.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        p = QPainter(img)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)  # keep alpha, take the colour
        p.fillRect(img.rect(), QColor(colour))
        p.end()
    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(ratio)
    return pix


def accent_logo(path: Path, colour: str | None = None) -> QImage:
    """The logo with any red in it recoloured to `colour` (default: the accent); white and black kept."""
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
    """Cobalt light around `widget` (a zero-offset shadow in the accent); follows the accent.
    Keep it for what is live or primary: the brief is restraint, not neon everywhere."""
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


def parse_colour(value: str) -> QColor:
    """A token value (#rrggbb or rgba(r, g, b, a)) as a QColor."""
    if value.startswith("rgba("):
        r, g, b, a = (float(v) for v in value[5:-1].split(","))
        return QColor(int(r), int(g), int(b), round(a * 255))
    return QColor(value)


def qcolor(name: str) -> QColor:
    """A token colour as a QColor, for code that paints (the preview, the signal path, the grid)."""
    return parse_colour(COLORS[name])


_grid_tiles: dict[tuple[str, str], QPixmap] = {}


def dot_grid(painter: QPainter, rect, step: int = 22) -> None:
    """The backdrop: `bg` with a faint technical dot grid, `step` px apart (a cached tile)."""
    key = (COLORS["bg"], COLORS["grid"])
    tile = _grid_tiles.get(key)
    if tile is None:
        tile = QPixmap(step * 2, step * 2)
        tile.setDevicePixelRatio(2.0)
        tile.fill(QColor(COLORS["bg"]))
        p = QPainter(tile)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor("grid"))
        p.drawEllipse(QRectF(step / 2 - 0.9, step / 2 - 0.9, 1.8, 1.8))
        p.end()
        _grid_tiles[key] = tile
    painter.fillRect(rect, QBrush(tile))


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


def eyebrow_font(font: QFont, size: int | None = None) -> QFont:
    """Small uppercase, widely tracked mono: section labels, card tabs, metadata keys."""
    font = QFont(font)
    font.setFamily(MONO)
    font.setPixelSize(size or TEXT["micro"] + 1)
    font.setCapitalization(QFont.Capitalization.AllUppercase)
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, TRACKING["eyebrow"])
    return font


_TRACKED_ROLES = {"section", "eyebrow", "tab"}  # roles drawn uppercase and tracked (a stylesheet can't)


def set_props(widget: QWidget, **props: object) -> QWidget:
    """Set dynamic properties the stylesheet selects on and re-polish the widget."""
    for key, value in props.items():
        widget.setProperty(key, value)
    if props.get("role") in _TRACKED_ROLES:
        f = widget.font()
        f.setCapitalization(QFont.Capitalization.AllUppercase)
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, TRACKING["eyebrow"])
        widget.setFont(f)
    elif props.get("role") == "display":
        f = widget.font()
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, TRACKING["display"])
        widget.setFont(f)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    return widget


def mono(widget: QWidget) -> QWidget:
    """Numbers, addresses, codes: Geist Mono."""
    return set_props(widget, mono=True)


# -- stylesheet images: switches and the combo chevron, drawn per theme into a cache folder --------

_IMG_DIR = Path(tempfile.gettempdir()) / "pixe11-ui"


def _switch(on: bool, enabled: bool) -> QImage:
    """A 34 x 20 switch (drawn at 2x): track, knob; the 'on' track in the accent."""
    w, h, k = 34, 20, 2
    img = QImage(w * k, h * k, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(k, k)
    track = QColor(COLORS["accent"]) if on else qcolor("raised_selected")
    if not enabled:
        track = qcolor("raised_hover") if not on else QColor(mix(COLORS["accent"], COLORS["surface"], 0.55))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(track)
    p.drawRoundedRect(QRectF(1, 2, w - 2, h - 4), (h - 4) / 2, (h - 4) / 2)
    if not on:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qcolor("border_strong"))
        p.drawRoundedRect(QRectF(1.5, 2.5, w - 3, h - 5), (h - 5) / 2, (h - 5) / 2)
    knob = QColor("#ffffff") if on else qcolor("text_2" if enabled else "text_3")
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(knob)
    d = h - 8
    x = w - 1 - 3 - d if on else 1 + 3
    p.drawEllipse(QRectF(x, 4, d, d))
    p.end()
    return img


def _stylesheet_images() -> dict[str, str]:
    """Paths (forward slashes, for url()) of the switch states and the chevron in the live tokens."""
    key = hashlib.sha1(repr(sorted(COLORS.items())).encode()).hexdigest()[:10]
    out: dict[str, str] = {}
    images = {
        "sw_off": lambda: _switch(False, True), "sw_on": lambda: _switch(True, True),
        "sw_off_dis": lambda: _switch(False, False), "sw_on_dis": lambda: _switch(True, False),
        "chevron": lambda: _svg_image(LUCIDE_DIR / "chevron-down.svg", COLORS["text_2"], 32, 2.0),
    }
    try:
        _IMG_DIR.mkdir(parents=True, exist_ok=True)
        for name, draw in images.items():
            path = _IMG_DIR / f"{name}-{key}.png"
            if not path.exists():
                draw().save(str(path))
            out[name] = path.as_posix()
    except OSError as e:  # no writable temp folder: plain checkboxes and the default arrow
        log.warning("stylesheet images not written: %s", e)
        return {}
    return out


def stylesheet() -> str:
    c, r, s, t = COLORS, RADIUS, SPACE, TEXT
    img = _stylesheet_images()
    switch = (f"""
QCheckBox::indicator {{ width: 34px; height: 20px; border: none; background: transparent; image: url("{img['sw_off']}"); }}
QCheckBox::indicator:checked {{ image: url("{img['sw_on']}"); }}
QCheckBox::indicator:disabled {{ image: url("{img['sw_off_dis']}"); }}
QCheckBox::indicator:checked:disabled {{ image: url("{img['sw_on_dis']}"); }}
""" if img else f"""
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {c["border_strong"]};
    border-radius: 4px;
    background: {c["raised"]};
}}
QCheckBox::indicator:checked {{ background: {c["accent"]}; border-color: {c["accent"]}; }}
QCheckBox::indicator:checked:disabled {{ background: {c["text_3"]}; border-color: {c["text_3"]}; }}
""")
    chevron = (f'QComboBox::down-arrow {{ image: url("{img["chevron"]}"); width: 14px; height: 14px; }}'
               if img else "")
    return f"""
* {{
    font-family: "{SANS}";
    font-size: {t["body"]}px;
    color: {c["text"]};
}}
QMainWindow {{ background: {c["bg"]}; }}
QWidget#central {{ background: transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollArea {{ border: none; }}
*[mono="true"] {{ font-family: "{MONO}"; }}

/* card tabs: a numbered, tracked uppercase label above each card (Swiss index) */
QPushButton[role="tab"] {{
    font-family: "{MONO}";
    font-size: {t["micro"] + 1}px;
    font-weight: 500;
    color: {c["tab"]};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 3px {s["s"]}px 3px {s["xs"]}px;
    min-height: 14px;  /* its icon and text: with 0 the panel squeezed the titles instead of scrolling */
    text-align: left;
}}
QPushButton[role="tab"]:hover {{ color: {c["tab_hover"]}; }}
QPushButton[role="tab"]:focus {{ border-color: {c["accent"]}; }}
QFrame[role="card"] {{
    background: {c["surface"]};
    border: 1px solid {c["border"]};
    border-bottom: 1px solid {c["shadow"]};
    border-radius: {r["card"]}px;
}}
QFrame[role="card"] QLabel {{ background: transparent; color: {c["text_2"]}; }}
QFrame[role="card"] QLabel[mono="true"], QFrame[role="card"] QLabel[role="title"] {{ color: {c["text"]}; }}

/* type roles */
QLabel[role="display"] {{ font-size: {t["display"]}px; font-weight: 500; color: {c["text"]}; }}
QLabel[role="title"], QFrame[role="card"] QLabel[role="title"] {{ font-size: {t["title"]}px; font-weight: 500; color: {c["text"]}; }}
QLabel[role="eyebrow"], QFrame[role="card"] QLabel[role="eyebrow"] {{
    font-family: "{MONO}"; font-size: {t["micro"] + 1}px; color: {c["text_3"]};
}}
QLabel[role="section"], QFrame[role="card"] QLabel[role="section"] {{
    font-family: "{MONO}"; font-size: {t["micro"] + 1}px; font-weight: 500; color: {c["text_3"]};
    padding-top: {s["s"]}px;
}}
QLabel[role="value"], QFrame[role="card"] QLabel[role="value"] {{ color: {c["accent_text"]}; }}
QLabel[role="secondary"] {{ color: {c["text_2"]}; }}
QLabel[role="error"], QFrame[role="card"] QLabel[role="error"] {{ color: {c["danger"]}; }}
QLabel[role="hint"], QFrame[role="card"] QLabel[role="hint"] {{ color: {c["text_3"]}; }}
QLabel[role="digits"], QFrame[role="card"] QLabel[role="digits"] {{
    font-family: "{MONO}"; font-size: {t["display"] * 2}px; font-weight: 500; color: {c["text"]};
}}
QLabel[role="brand"] {{ font-size: {t["title"]}px; font-weight: 500; color: {c["text"]}; }}

/* status dot: blue light when live, green ready, amber waiting, red failed */
QLabel[role="dot"], QFrame[role="card"] QLabel[role="dot"] {{
    min-width: 8px; max-width: 8px; min-height: 8px; max-height: 8px; border-radius: 4px; background: {c["text_3"]};
}}
QFrame[role="card"] QLabel[role="dot"][tone="live"] {{ background: {c["accent_hover"]}; }}
QFrame[role="card"] QLabel[role="dot"][tone="ok"] {{ background: {c["success"]}; }}
QFrame[role="card"] QLabel[role="dot"][tone="wait"] {{ background: {c["warning"]}; }}
QFrame[role="card"] QLabel[role="dot"][tone="error"] {{ background: {c["danger"]}; }}
QLabel[role="state"], QFrame[role="card"] QLabel[role="state"] {{
    font-family: "{MONO}"; font-size: {t["small"]}px; color: {c["text"]};
}}

/* buttons */
QPushButton {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["s"]}px {s["l"]}px;
    min-height: 20px;
    font-weight: 500;
}}
QPushButton:hover {{ background: {c["raised_hover"]}; border-color: {c["border_strong"]}; }}
QPushButton:pressed {{ background: {c["raised_selected"]}; }}
QPushButton:focus {{ border-color: {c["accent"]}; }}
QPushButton:disabled {{ color: {c["text_3"]}; background: transparent; border-color: {c["border"]}; }}
QToolButton {{
    color: {c["text"]};
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["s"]}px {s["l"]}px;
    min-height: 20px;
    font-weight: 500;
}}
QToolButton:hover {{ background: {c["raised_hover"]}; border-color: {c["border_strong"]}; }}
QToolButton:pressed {{ background: {c["raised_selected"]}; }}
QToolButton:focus {{ border-color: {c["accent"]}; }}
QToolButton:disabled {{ color: {c["text_3"]}; background: transparent; border-color: {c["border"]}; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton[role="primary"] {{
    background: {c["accent"]};
    color: {c["on_accent"]};
    border-color: {c["accent"]};
}}
QPushButton[role="primary"]:hover {{ background: {c["accent_hover"]}; border-color: {c["accent_hover"]}; }}
QPushButton[role="primary"]:focus {{ border-color: {c["text"]}; }}
QPushButton[role="primary"]:disabled {{ background: {c["raised"]}; color: {c["text_3"]}; border-color: {c["border"]}; }}

/* segmented control: a recessed track, the selected segment lifted */
QFrame[role="segmented"] {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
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
QPushButton[segment="true"]:hover {{ color: {c["text"]}; background: transparent; }}
QPushButton[segment="true"]:checked {{
    background: {c["surface"]};
    color: {c["text"]};
    border-color: {c["border_strong"]};
    font-weight: 500;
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
QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{ border-color: {c["border_strong"]}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {c["accent"]}; background: {c["surface"]}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {c["text_3"]}; background: transparent; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
{chevron}
QComboBox QAbstractItemView {{
    background: {c["surface"]};
    border: 1px solid {c["border_strong"]};
    border-radius: {r["control"]}px;
    padding: {s["xs"]}px;
    selection-background-color: {c["accent_soft"]};
    selection-color: {c["text"]};
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: none; background: transparent; }}

QCheckBox {{ spacing: {s["s"]}px; background: transparent; }}
QCheckBox:disabled {{ color: {c["text_3"]}; }}
{switch}
QSlider::groove:horizontal {{ height: 2px; background: {c["raised_selected"]}; border-radius: 1px; }}
QSlider::sub-page:horizontal {{ background: {c["accent"]}; border-radius: 1px; }}
QSlider::handle:horizontal {{
    width: 10px; height: 10px; margin: -6px 0;  /* 14 px with the border, centred on the 2 px groove */
    background: {c["surface"]};
    border: 2px solid {c["accent"]};
    border-radius: 7px;
}}
QSlider::handle:horizontal:focus, QSlider::handle:horizontal:hover {{ background: {c["accent"]}; border-color: {c["accent_hover"]}; }}
QSlider::sub-page:horizontal:disabled {{ background: {c["raised_hover"]}; }}
QSlider::handle:horizontal:disabled {{ background: {c["raised"]}; border-color: {c["text_3"]}; }}

QListWidget {{
    background: {c["raised"]};
    border: 1px solid {c["border"]};
    border-radius: {r["control"]}px;
    padding: {s["xs"]}px;
    outline: none;
}}
QListWidget::item {{ padding: {s["s"]}px; border-radius: 6px; }}
QListWidget::item:hover {{ background: {c["raised_hover"]}; }}
QListWidget::item:selected {{ background: {c["accent_soft"]}; color: {c["text"]}; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c["raised_selected"]}; border-radius: 3px; min-height: 24px; margin: 0 1px; }}
QScrollBar::handle:vertical:hover {{ background: {c["text_3"]}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* status bar: a quiet terminal line */
QStatusBar {{ background: {c["surface"]}; border-top: 1px solid {c["border"]}; min-height: 28px; }}
QStatusBar QLabel {{ font-family: "{MONO}"; font-size: {t["small"]}px; color: {c["text_3"]}; padding: 0 {s["s"]}px; }}
QStatusBar QLabel[role="value"] {{ color: {c["text_2"]}; }}
QStatusBar::item {{ border: none; }}
QPushButton[role="icon"] {{ padding: 0; min-height: 0; background: transparent; border-color: transparent; }}
QPushButton[role="icon"]:hover {{ background: {c["raised"]}; border-color: {c["border"]}; }}
QPushButton[role="quiet"] {{
    background: transparent; color: {c["accent_text"]}; border-color: transparent;
    padding: {s["xs"]}px {s["s"]}px;
}}
QPushButton[role="quiet"]:hover {{ background: {c["raised"]}; border-color: {c["border"]}; }}
QPushButton[role="quiet"]:focus {{ border-color: {c["accent"]}; }}
QToolTip {{
    background: {c["surface"]}; color: {c["text"]}; border: 1px solid {c["border_strong"]};
    border-radius: 6px; padding: {s["xs"]}px {s["s"]}px; font-size: {t["small"]}px;
}}
QMessageBox, QInputDialog, QFileDialog {{ background: {c["surface"]}; }}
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
