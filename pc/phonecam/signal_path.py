"""The signal path: SOURCE ──▶ PIXE11 ──▶ OUTPUT, drawn above the preview.

The centrepiece of the window. Three technical panels joined by links; while video flows the
links carry moving cobalt dashes with a soft light under them, and an idle link is a dotted
terminal line. Every word in it comes from real state (`ui.MainWindow._refresh_path`): the
connection state, the stream stats, the active look, GPU use, the output size and whether the
camera and the phone mic are being delivered.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme

TONES = ("idle", "wait", "live", "ok", "error")  # dot colours: grey, amber, accent light, green, red


@dataclass
class Node:
    label: str  # eyebrow, e.g. "Source"
    icon: str  # theme.LUCIDE key
    title: str = "--"
    lines: list[str] = field(default_factory=list)  # mono metadata, at most two shown
    tone: str = "idle"


def tone_colour(tone: str) -> QColor:
    return theme.qcolor({"live": "accent_hover", "ok": "success", "wait": "warning",
                         "error": "danger"}.get(tone, "text_3"))


class SignalPath(QWidget):
    """Three nodes and two links. `set_node(i, ...)` updates a node, `set_link(i, caption)` the
    small mono caption under a link, `set_flow(on)` starts or stops the moving dashes."""

    HEIGHT = 120
    LINK = 84  # px between two nodes

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.nodes = [Node("Source", "phone", "Phone"), Node("Pixe11", "engine", "Pipeline"),
                      Node("Output", "camera", "Pixe11 camera")]
        self.links = ["", ""]
        self.flowing = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(theme.MOTION["flow"])
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Signal path")

    def sizeHint(self) -> QSize:
        return QSize(640, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(420, self.HEIGHT)

    # -- state ---------------------------------------------------------------

    def set_node(self, i: int, title: str, lines: list[str] | tuple[str, ...] = (), tone: str = "idle",
                 icon: str | None = None, label: str | None = None) -> None:
        n = self.nodes[i]
        new = (title, list(lines), tone if tone in TONES else "idle", icon or n.icon, label or n.label)
        if new != (n.title, n.lines, n.tone, n.icon, n.label):
            n.title, n.lines, n.tone, n.icon, n.label = new
            self.update()
        self.setAccessibleDescription(self.describe())

    def set_link(self, i: int, caption: str) -> None:
        if self.links[i] != caption:
            self.links[i] = caption
            self.update()

    def set_flow(self, on: bool) -> None:
        on = bool(on)
        if on == self.flowing:
            return
        self.flowing = on
        if on:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def describe(self) -> str:
        """The path as one line of text (accessibility and tests)."""
        return "  ->  ".join(f"{n.label}: {n.title}" + (f" ({', '.join(n.lines)})" if n.lines else "")
                             for n in self.nodes)

    def _tick(self) -> None:
        self._phase = (self._phase + 1.2) % 1000.0
        self.update()

    # -- painting --------------------------------------------------------------

    def _rects(self) -> list[QRectF]:
        w = (self.width() - 2 * self.LINK - 2) / 3
        top, h = 6.0, self.HEIGHT - 14.0
        return [QRectF(1 + i * (w + self.LINK), top, w, h) for i in range(3)]

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rects = self._rects()
        for i in range(2):
            self._paint_link(p, rects[i], rects[i + 1], i)
        for rect, node in zip(rects, self.nodes):
            self._paint_node(p, rect, node)
        p.end()

    def _font(self, family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        f = QFont(family)
        f.setPixelSize(px)
        f.setWeight(weight)
        return f

    def _paint_node(self, p: QPainter, rect: QRectF, node: Node) -> None:
        live = node.tone in ("live", "ok")
        accent = theme.qcolor("accent")
        if node.tone == "live":  # restrained light: three soft rings, only around what is live
            for k, alpha in ((6, 18), (3.5, 30), (1.5, 52)):
                c = QColor(accent)
                c.setAlpha(alpha)
                p.setPen(QPen(c, k))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect, theme.RADIUS["card"], theme.RADIUS["card"])
        shadow = theme.qcolor("shadow")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawRoundedRect(rect.translated(0, 2), theme.RADIUS["card"], theme.RADIUS["card"])
        p.setBrush(theme.qcolor("surface"))
        if node.tone == "live":
            border = QColor(accent)
            border.setAlpha(210)
        else:
            border = theme.qcolor("border_strong" if live else "border")
        p.setPen(QPen(border, 1))
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), theme.RADIUS["card"], theme.RADIUS["card"])

        pad = 14.0
        x, y = rect.x() + pad, rect.y() + 12
        inner = rect.width() - 2 * pad
        icon = theme.tinted_icon(node.icon, theme.COLORS["accent_text" if node.tone == "live" else "text_2"],
                                 size=14, stroke=2.0)
        if not icon.isNull():
            p.drawPixmap(QPointF(x, y), icon)
        eyebrow = theme.eyebrow_font(self.font(), 10)
        p.setFont(eyebrow)
        p.setPen(theme.qcolor("text_3"))
        p.drawText(QRectF(x + 20, y - 1, inner - 40, 16), Qt.AlignmentFlag.AlignVCenter, node.label)
        dot = tone_colour(node.tone)  # status dot, top right; a halo when live
        centre = QPointF(rect.right() - pad - 3, y + 7)
        p.setPen(Qt.PenStyle.NoPen)
        if node.tone == "live":
            halo = QColor(dot)
            halo.setAlpha(60)
            p.setBrush(halo)
            p.drawEllipse(centre, 6.5, 6.5)
        p.setBrush(dot)
        p.drawEllipse(centre, 3.5, 3.5)

        title_font = self._font(theme.SANS, 15, QFont.Weight.Medium)
        p.setFont(title_font)
        p.setPen(theme.qcolor("text"))
        fm = QFontMetricsF(title_font)
        p.drawText(QRectF(x, y + 22, inner, 22), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(node.title, Qt.TextElideMode.ElideRight, inner))
        meta = self._font(theme.MONO, 11)
        p.setFont(meta)
        p.setPen(theme.qcolor("text_2"))
        fm = QFontMetricsF(meta)
        for k, line in enumerate(node.lines[:2]):
            p.drawText(QRectF(x, y + 46 + k * 16, inner, 16), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(line, Qt.TextElideMode.ElideRight, inner))

    def _paint_link(self, p: QPainter, a: QRectF, b: QRectF, i: int) -> None:
        y = a.center().y()
        x0, x1 = a.right() + 8, b.left() - 10
        accent = theme.qcolor("accent")
        if self.flowing:
            under = QColor(accent)
            under.setAlpha(40)
            p.setPen(QPen(under, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x0, y), QPointF(x1, y))
            base = QColor(accent)
            base.setAlpha(110)
            p.setPen(QPen(base, 1.2))
            p.drawLine(QPointF(x0, y), QPointF(x1, y))
            dash = QPen(theme.qcolor("accent_hover"), 2, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap)
            dash.setDashPattern([3, 4])
            dash.setDashOffset(-self._phase)
            p.setPen(dash)
            p.drawLine(QPointF(x0, y), QPointF(x1 - 4, y))
            head = theme.qcolor("accent_hover")
        else:  # idle: a dotted terminal line
            dots = QPen(theme.qcolor("text_3"), 1.4, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap)
            dots.setDashPattern([0.1, 3.2])
            p.setPen(dots)
            p.drawLine(QPointF(x0, y), QPointF(x1 - 4, y))
            head = theme.qcolor("text_3")
        arrow = QPainterPath()  # a chevron head
        arrow.moveTo(x1 - 5, y - 4)
        arrow.lineTo(x1, y)
        arrow.lineTo(x1 - 5, y + 4)
        p.setPen(QPen(head, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(arrow)
        caption = self.links[i]
        if caption:
            f = theme.eyebrow_font(self.font(), 9)
            p.setFont(f)
            p.setPen(theme.qcolor("text_3"))
            p.drawText(QRectF(x0 - 6, y + 6, x1 - x0 + 12, 16), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                       caption)
