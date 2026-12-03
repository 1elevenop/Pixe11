"""Epoch design tokens and the one Qt stylesheet built from them (black theme).

Every colour, size and font the PC window uses comes from here; widgets opt into variants with
dynamic properties (`mono`, `role`, `segment`) that the stylesheet selects on.
Source of truth: Epoch `src/styles/tokens.css`.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import QApplication, QWidget

log = logging.getLogger(__name__)

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"  # logo PNGs (eyex1-icon, eyex1-mark)

COLORS = {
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
    "accent": "#f5332c",
    "on_accent": "#000000",
    "success": "#7fae84",
    "danger": "#f5332c",
    "tab": "#e8e5da",
}
RADIUS = {"control": 8, "card": 12, "sheet": 16}
SPACE = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 20, "xxl": 24}
TEXT = {"small": 12, "body": 14, "large": 16, "title": 20, "display": 28}
MOTION = {"press": 150, "enter": 200}  # ms; one curve (OutCubic)
SANS = "Geist"
MONO = "Geist Mono"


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
    font-weight: 400;
    color: {c["on_accent"]};
    background: {c["tab"]};
    border: 1px solid {c["tab"]};
    border-radius: 0;
    border-top-left-radius: {r["control"]}px;
    border-top-right-radius: {r["control"]}px;
    padding: 2px {s["m"]}px;
    min-height: 0;
}}
QPushButton[role="tab"][expanded="false"] {{ border-radius: {r["control"]}px; }}
QPushButton[role="tab"]:hover {{ background: #ffffff; border-color: #ffffff; }}
QPushButton[role="tab"]:focus {{ border-color: {c["tab"]}; text-decoration: underline; }}
QFrame[role="card"] {{
    background: {c["surface"]};
    border: 1px solid {c["border"]};
    border-radius: {r["card"]}px;
}}
QFrame[role="card"] QLabel {{ background: transparent; color: {c["text_2"]}; }}
QFrame[role="card"] QLabel[mono="true"], QFrame[role="card"] QLabel[role="title"] {{ color: {c["text"]}; }}
QLabel[role="title"] {{ font-size: {t["large"]}px; font-weight: 500; }}
QLabel[role="secondary"] {{ color: {c["text_2"]}; }}
QLabel[role="error"], QFrame[role="card"] QLabel[role="error"] {{ color: {c["danger"]}; }}
QLabel[role="hint"] {{ color: {c["text_3"]}; }}
QLabel[role="brand"] {{ font-size: {t["title"]}px; font-weight: 500; color: {c["text"]}; }}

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
    background: {c["text"]};
    color: {c["on_accent"]};
    border-color: {c["text"]};
}}
QPushButton[role="primary"]:hover {{ background: #ffffff; }}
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
QSlider::sub-page:horizontal {{ background: {c["text_2"]}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    width: 14px; height: 14px; margin: -5px 0;
    background: {c["text"]};
    border-radius: 7px;
}}
QSlider::handle:horizontal:focus, QSlider::handle:horizontal:hover {{ background: {c["accent"]}; }}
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
QToolTip {{ background: {c["raised"]}; color: {c["text"]}; border: 1px solid {c["border"]}; }}
"""


def apply(app: QApplication) -> None:
    """Load the fonts and install the stylesheet on the whole application."""
    load_fonts()
    app.setStyle("Fusion")  # the native Windows style ignores parts of a stylesheet
    app.setStyleSheet(stylesheet())
