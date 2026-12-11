"""ASCII: the picture drawn as text characters, live (ROADMAP §7 A).

The output frame is cut into cells (`cell` px wide, twice as tall, as a terminal's character); each
cell becomes one character picked by the cell's mean brightness from a ramp (dark -> bright), drawn
in a colour over a background. It runs after the colour table and the look's optical effects and
before the aspect bars (pipeline._transformed), so apps, the preview, photos and recordings get it.

Settings (effects.Adjustments, all 0 = default; `ascii` 0 = off), shown in the Effects card's
ASCII section (ascii_panel.py):
- ascii_size -4..24: cell width = 8 + ascii_size px (4..32, even), cell height = twice that;
- ascii_chars: CHARSETS index (Classic, Blocks, Binary, Custom: the text in `ascii_text`);
- ascii_colour: COLOURS index (the cell's own colour, one colour, green terminal, the accent);
- ascii_fg: the "one colour" as 0xFFFFFF - 0xRRGGBB (so 0 = white);
- ascii_background: BACKGROUNDS index (black, the picture dimmed, a custom colour);
- ascii_bg: the custom background as 0xRRGGBB (0 = black);
- ascii_invert: 1 = bright cells get the sparse characters; ascii_contrast 0..100: stretches the
  brightness around mid grey before the character is picked.

Everything per frame is integer maths on the NV12 bytes, done the same way by the GPU (one cells
pass + one pass per plane, `apply_gpu`) and the CPU (`apply`), so both give the same bytes:
- per cell: mean Y, U, V = floor(sum / pixels) over the pixels inside the frame (edge cells are cut);
- character = IDX_LUT[mean Y]; coverage a (0..255) from the glyph atlas, rendered once with Qt from
  the bundled Geist Mono (the block shades ░▒▓█ are drawn as dither patterns: Geist Mono has none);
  chroma uses each 2x2 block's coverage, (a00 + a01 + a10 + a11 + 2) >> 2;
- out = (bg * (255 - a) + fg * a + 127) // 255 per byte, with fg / bg the YUV of the chosen colours,
  the cell's mean (original colours) or the pixel dimmed, (v * DIM + c * (256 - DIM)) >> 8.
The CPU stamps pre-blended glyph tiles (one gather per plane) when it can, in stripes of cell rows
on lut's thread pool.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

log = logging.getLogger("phonecam.ascii_fx")

SECTION = "ASCII"
KEYS = ("ascii", "ascii_size", "ascii_chars", "ascii_colour", "ascii_fg", "ascii_background", "ascii_bg",
        "ascii_invert", "ascii_contrast")
HINT = "Draws the picture with text characters, picked by brightness"
BASE_CELL = 8  # px: the cell width at ascii_size 0
MIN_CELL, MAX_CELL = 4, 32
MAX_TEXT = 32  # characters of a custom ramp
CLASSIC = " .:-=+*#%@"
# (name, ramp dark -> bright); Binary goes blank, then the thinner 1, then 0
CHARSETS = [("Classic", CLASSIC), ("Blocks", " ░▒▓█"), ("Binary", " 10"), ("Custom", "")]
CUSTOM = 3
COLOURS = ["Original colours", "One colour", "Green terminal", "Accent colour"]
ORIGINAL, ONE, GREEN, ACCENT = range(4)
BACKGROUNDS = ["Black", "Picture, dimmed", "Custom colour"]
BLACK, DIMMED, CUSTOM_BG = range(3)
GREEN_RGB = 0x33FF66
FG_LIFT = 0.45  # original colours: gamma that lifts a dark cell's character colour
DIM = 80  # the dimmed picture keeps DIM/256 of its distance from black / grey
_FONT = Path(__file__).resolve().parent / "fonts" / "GeistMono-Regular.ttf"
_SHADES = {"░": 1, "▒": 2, "▓": 3, "█": 4}  # dithered quarters of the cell


def cell_width(size: float) -> int:
    """ascii_size -> cell width in px (even, MIN_CELL..MAX_CELL)."""
    return int(min(MAX_CELL, max(MIN_CELL, round((BASE_CELL + size) / 2) * 2)))


def fg_value(rgb: int) -> float:
    """0xRRGGBB -> the ascii_fg value (0 = white)."""
    return float(0xFFFFFF - (int(rgb) & 0xFFFFFF))


def fg_rgb(value: float) -> int:
    return 0xFFFFFF - (int(value) & 0xFFFFFF)


def rgb_hex(rgb: int) -> str:
    return f"#{int(rgb) & 0xFFFFFF:06X}"


def parse_hex(text: str, default: int = 0) -> int:
    try:
        return int(str(text).strip().lstrip("#")[:6], 16) & 0xFFFFFF
    except ValueError:
        return default


def ramp(chars: int, text: str = "") -> str:
    """The characters, dark -> bright, for a CHARSETS index (Custom: `text`, else Classic)."""
    if int(chars) == CUSTOM:
        custom = "".join(c for c in str(text) if c.isprintable())[:MAX_TEXT]
        return custom if len(custom) >= 1 else CLASSIC
    return CHARSETS[int(min(len(CHARSETS) - 1, max(0, chars)))][1]


@dataclass(frozen=True)
class AsciiParams:
    cell: int = BASE_CELL
    chars: str = CLASSIC
    colour: int = ORIGINAL
    fg: int = 0xFFFFFF  # 0xRRGGBB, used by ONE (GREEN and ACCENT are filled in by `params`)
    background: int = BLACK
    bg: int = 0x000000
    invert: bool = False
    contrast: float = 0.0


def params(adj, text: str = "", accent: str = "#2F5BFF") -> AsciiParams | None:
    """The renderer's parameters from effects.Adjustments (None while ASCII is off)."""
    if not adj.ascii:
        return None
    colour = int(adj.ascii_colour)
    fg = {ONE: fg_rgb(adj.ascii_fg), GREEN: GREEN_RGB, ACCENT: parse_hex(accent, 0xFFFFFF)}.get(colour, 0xFFFFFF)
    return AsciiParams(cell=cell_width(adj.ascii_size), chars=ramp(adj.ascii_chars, text),
                       colour=colour if colour in range(4) else ORIGINAL, fg=fg,
                       background=int(adj.ascii_background) if int(adj.ascii_background) in range(3) else BLACK,
                       bg=int(adj.ascii_bg) & 0xFFFFFF, invert=bool(adj.ascii_invert),
                       contrast=float(adj.ascii_contrast))


def without(adj):
    """effects.Adjustments with the ASCII settings at 0 (for what doesn't depend on them)."""
    return replace(adj, **dict.fromkeys(KEYS, 0.0))


def yuv_of(rgb: int) -> tuple[int, int, int]:
    """0xRRGGBB -> BT.709 limited-range (Y, U, V) bytes."""
    from .lut import rgb_to_yuv

    c = np.array([(rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255], np.float32) / 255
    y, u, v = np.clip(np.rint(rgb_to_yuv(c[None])[0]), 0, 255).astype(int)
    return int(y), int(u), int(v)


def index_lut(n: int, contrast: float = 0.0, invert: bool = False) -> np.ndarray:
    """Cell mean Y (0..255) -> ramp index (0..n-1): limited range to 0..1, contrast around mid grey."""
    t = np.clip((np.arange(256, dtype=np.float64) - 16) / 219, 0, 1)
    t = np.clip((t - 0.5) * (1 + 2 * max(0.0, min(100.0, contrast)) / 100) + 0.5, 0, 1)
    if invert:
        t = 1 - t
    return np.minimum(n - 1, np.floor(t * n)).astype(np.uint8)


# -- glyph atlas ------------------------------------------------------------------------

_font_lock = threading.Lock()
_family: str | None = None


def _font_family() -> str:
    """Geist Mono, loaded from the bundled file once (theme.apply may not have run: tests, tools)."""
    global _family
    with _font_lock:
        if _family is None:
            from PySide6.QtGui import QFontDatabase

            fid = QFontDatabase.addApplicationFont(str(_FONT))
            families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            _family = families[0] if families else "Consolas"
            if not families:
                log.warning("Geist Mono not loaded from %s; using %s", _FONT, _family)
        return _family


def _shade(level: int, cw: int, ch: int) -> np.ndarray:
    """A block element as a dither pattern: level 1..4 quarters of the pixels lit (4 = full block)."""
    y, x = np.mgrid[0:ch, 0:cw]
    lit = {1: (x % 2 == 0) & (y % 2 == 0), 2: (x + y) % 2 == 0, 3: ~((x % 2 == 1) & (y % 2 == 1)),
           4: np.ones((ch, cw), bool)}[level]
    return np.where(lit, 255, 0).astype(np.uint8)


def render_atlas(chars: str, cw: int, ch: int) -> np.ndarray:
    """Coverage (0..255) of each character centred in a cw x ch cell: (len(chars), ch, cw) uint8.
    Needs a QGuiApplication (QPainter into a QImage; works on any thread)."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

    n = len(chars)
    img = QImage(n * cw, ch, QImage.Format.Format_Grayscale8)
    img.fill(0)
    font = QFont(_font_family())
    font.setPixelSize(max(4, int(min(cw / 0.6, ch / 1.25))))  # Geist Mono: 0.6 em wide
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    metrics = QFontMetricsF(font)
    baseline = (ch + metrics.ascent() - metrics.descent()) / 2
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255))
    for i, c in enumerate(chars):
        if c in _SHADES or c.isspace():
            continue
        p.setClipRect(QRectF(i * cw, 0, cw, ch))
        p.drawText(QPointF(i * cw + (cw - metrics.horizontalAdvance(c)) / 2, baseline), c)
    p.end()
    rows = np.frombuffer(img.constBits(), np.uint8, img.bytesPerLine() * ch).reshape(ch, img.bytesPerLine())
    atlas = rows[:, :n * cw].reshape(ch, n, cw).transpose(1, 0, 2).copy()
    for i, c in enumerate(chars):
        if c in _SHADES:
            atlas[i] = _shade(_SHADES[c], cw, ch)
        elif c.isspace():
            atlas[i] = 0
    return atlas


# -- the renderer ---------------------------------------------------------------------

def blend(bg, fg, a) -> np.ndarray:
    """(bg * (255 - a) + fg * a + 127) // 255 for bytes, exactly, in uint16 (x // 255 for x < 65153
    is (x + (x >> 8) + 1) >> 8); arrays broadcast. Returns uint8."""
    a = np.asarray(a).astype(np.uint16)
    x = (255 - a) * np.asarray(bg, np.uint16)
    x = x + a * np.asarray(fg, np.uint16)
    x += 127
    x += x >> 8
    x += 1
    x >>= 8
    return x.astype(np.uint8)


def _void_rows(tiles: np.ndarray) -> np.ndarray:
    """(N, th, tw) uint8 tiles as N*th rows of tw bytes each (one numpy element per tile row)."""
    t = np.ascontiguousarray(tiles)
    return t.reshape(-1, t.shape[2]).view(np.dtype((np.void, t.shape[2]))).ravel()


def _stamp(rows: np.ndarray, keys: np.ndarray, th: int, tw: int) -> np.ndarray:
    """Tiles `keys` (rb, cols) laid out as an image (rb * th, cols * tw), from `_void_rows`."""
    k = keys.astype(np.intp)[:, None, :] * th + np.arange(th)[None, :, None]
    return rows.take(k).view(np.uint8).reshape(keys.shape[0] * th, keys.shape[1] * tw)


_TABLE_BYTES = 8 << 20  # per-cell-colour tile tables bigger than this: blend per pixel instead


class AsciiRenderer:
    """One setting of the effect: the atlas and the tables, ready for every frame (thread-safe)."""

    def __init__(self, p: AsciiParams) -> None:
        self.p = p
        self.cw, self.ch = cw, ch = p.cell, 2 * p.cell
        self.n = n = len(p.chars)
        self.atlas = render_atlas(p.chars, cw, ch)  # (n, ch, cw)
        a = self.atlas.astype(np.uint16)
        self.atlas_c = ((a[:, 0::2, 0::2] + a[:, 1::2, 0::2] + a[:, 0::2, 1::2] + a[:, 1::2, 1::2] + 2) >> 2
                        ).astype(np.uint8)  # (n, ch/2, cw/2): each chroma sample's 2x2 block
        self.idx_lut = index_lut(n, p.contrast, p.invert)
        # original colours: the cell's mean, lifted (the character's density already shows how dark it is;
        # dark on sparse would show twice): Y' = 16 + 219 * t ** 0.45
        t = np.clip((np.arange(256) - 16) / 219, 0, 1)
        self.fg_lut = np.rint(16 + 219 * t ** FG_LIFT).astype(np.uint8)
        self.fg = None if p.colour == ORIGINAL else yuv_of(p.fg)
        self.bg = None if p.background == DIMMED else yuv_of(p.bg if p.background == CUSTOM_BG else 0)
        self.dim_y = ((np.arange(256) * DIM + 16 * (256 - DIM)) >> 8).astype(np.uint8)
        self.dim_c = ((np.arange(256) * DIM + 128 * (256 - DIM)) >> 8).astype(np.uint8)
        a_c2 = np.repeat(self.atlas_c, 2, axis=2)  # (n, ch/2, cw): coverage per U, V byte
        self._cov_y, self._cov_c = _void_rows(self.atlas), _void_rows(a_c2)
        self._mode = "pixel"
        if self.fg is not None and self.bg is not None:  # both fixed: pre-blended tiles, one gather
            fy, fu, fv = self.fg
            by, bu, bv = self.bg
            self._tile_y = _void_rows(blend(by, fy, self.atlas))
            self._tile_uv = _void_rows(blend(np.tile([bu, bv], cw // 2), np.tile([fu, fv], cw // 2), a_c2))
            self._mode = "fixed"
        elif self.bg is not None and 256 * n * ch * cw * 3 // 2 <= _TABLE_BYTES:  # a tile per colour
            by, bu, bv = self.bg
            f = np.arange(256, dtype=np.uint16)[:, None, None, None]
            self._tile_yf = _void_rows(blend(by, f, self.atlas[None]).reshape(256 * n, ch, cw))
            self._tile_uf = _void_rows(blend(bu, f, self.atlas_c[None]).reshape(256 * n, ch // 2, cw // 2))
            self._tile_vf = _void_rows(blend(bv, f, self.atlas_c[None]).reshape(256 * n, ch // 2, cw // 2))
            self._mode = "cell"

    def grid(self, w: int, h: int) -> tuple[int, int]:
        """(columns, rows) of cells on a w x h frame, the right and bottom ones cut by the edge."""
        return -(-w // self.cw), -(-h // self.ch)

    # -- CPU ----------------------------------------------------------------------------

    def cells(self, frame: np.ndarray, w: int, h: int, r0: int = 0, r1: int | None = None):
        """Per cell of cell rows r0..r1: (mean Y, mean U, mean V) as (rows, cols) int arrays."""
        cw, ch = self.cw, self.ch
        r1 = self.grid(w, h)[1] if r1 is None else r1
        y0, y1 = r0 * ch, min(h, r1 * ch)
        xs, ys = np.arange(0, w, cw), np.arange(0, y1 - y0, ch)
        nx = np.minimum(cw, w - xs)
        ny = np.minimum(ch, (y1 - y0) - ys)
        sy = np.add.reduceat(np.add.reduceat(frame[y0:y1], xs, axis=1, dtype=np.uint32), ys, axis=0,
                             dtype=np.uint32).astype(np.intp)
        uv = frame[h + y0 // 2:h + y1 // 2].reshape((y1 - y0) // 2, w // 2, 2)
        suv = np.add.reduceat(np.add.reduceat(uv, xs // 2, axis=1, dtype=np.uint32), ys // 2, axis=0,
                              dtype=np.uint32).astype(np.intp)
        n_c = (ny // 2)[:, None] * (nx // 2)[None, :]
        return sy // (ny[:, None] * nx[None, :]), suv[..., 0] // n_c, suv[..., 1] // n_c

    def apply(self, frame: np.ndarray, w: int, h: int, threads: int | None = None) -> np.ndarray:
        """The effect on a uint8 NV12 frame (h * 3 / 2, w) on the CPU; returns a new buffer."""
        from .lut import _MAX_THREADS, _STRIPE_MIN_PIXELS, _executor

        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w):
            return frame
        frame = np.ascontiguousarray(frame)
        out = np.empty_like(frame)
        rows = self.grid(w, h)[1]
        n = threads or (_MAX_THREADS if w * h >= _STRIPE_MIN_PIXELS else 1)
        bounds = sorted({round(i * rows / n) for i in range(n + 1)})
        if len(bounds) <= 2:
            self._band(frame, out, w, h, 0, rows)
            return out
        for f in [_executor().submit(self._band, frame, out, w, h, a, b) for a, b in zip(bounds, bounds[1:])]:
            f.result()
        return out

    def _band(self, frame: np.ndarray, out: np.ndarray, w: int, h: int, r0: int, r1: int) -> None:
        """Cell rows r0..r1: stats, characters, then both planes of `out`."""
        cw, ch, n = self.cw, self.ch, self.n
        my, mu, mv = self.cells(frame, w, h, r0, r1)
        idx = self.idx_lut[my].astype(np.intp)
        y0, y1 = r0 * ch, min(h, r1 * ch)
        rb, cols = idx.shape
        ph, pw = rb * ch, cols * cw  # the band padded to whole cells; cut to the frame at the end
        oy, ouv = out[y0:y1], out[h + y0 // 2:h + y1 // 2]
        if self._mode == "fixed":
            oy[:] = _stamp(self._tile_y, idx, ch, cw)[:y1 - y0, :w]
            ouv[:] = _stamp(self._tile_uv, idx, ch // 2, cw)[:(y1 - y0) // 2, :w]
            return
        if self._mode == "cell":
            fy = self.fg_lut[my].astype(np.intp)
            oy[:] = _stamp(self._tile_yf, fy * n + idx, ch, cw)[:y1 - y0, :w]
            full = np.empty((ph // 2, pw), np.uint8)
            full[:, 0::2] = _stamp(self._tile_uf, mu.astype(np.intp) * n + idx, ch // 2, cw // 2)
            full[:, 1::2] = _stamp(self._tile_vf, mv.astype(np.intp) * n + idx, ch // 2, cw // 2)
            ouv[:] = full[:(y1 - y0) // 2, :w]
            return
        # per pixel: the dimmed picture behind, or tables too big for a long custom ramp
        a = _stamp(self._cov_y, idx, ch, cw).reshape(rb, ch, cols, cw)
        if self.fg is None:
            fg = self.fg_lut[my][:, None, :, None]
            fuv = np.empty((rb, 1, cols, cw), np.uint8)
            fuv[..., 0::2], fuv[..., 1::2] = mu[:, None, :, None], mv[:, None, :, None]
        else:
            fg, fuv = self.fg[0], np.tile(self.fg[1:], cw // 2)
        if self.bg is None:
            bg = self._padded(self.dim_y[frame[y0:y1]], ph, pw).reshape(rb, ch, cols, cw)
            buv = self._padded(self.dim_c[frame[h + y0 // 2:h + y1 // 2]], ph // 2, pw).reshape(rb, ch // 2, cols, cw)
        else:
            bg, buv = self.bg[0], np.tile(self.bg[1:], cw // 2)
        oy[:] = blend(bg, fg, a).reshape(ph, pw)[:y1 - y0, :w]
        a_c = _stamp(self._cov_c, idx, ch // 2, cw).reshape(rb, ch // 2, cols, cw)
        ouv[:] = blend(buv, fuv, a_c).reshape(ph // 2, pw)[:(y1 - y0) // 2, :w]

    @staticmethod
    def _padded(plane: np.ndarray, ph: int, pw: int) -> np.ndarray:
        if plane.shape == (ph, pw):
            return plane
        out = np.zeros((ph, pw), np.uint8)
        out[:plane.shape[0], :plane.shape[1]] = plane
        return out

    # -- GPU ----------------------------------------------------------------------------

    def apply_gpu(self, g, frame: np.ndarray, w: int, h: int) -> np.ndarray:
        """The same effect with gpu.GpuEffects `g` (this thread's): one upload, a cells pass at cell
        resolution, a pass per plane, one readback. Raises gpu.GpuError on a GL problem."""
        from . import gpu

        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w):
            return frame
        g.make_current()
        f = g.f
        frame = np.ascontiguousarray(frame)
        out = np.empty_like(frame)
        cw, ch, n = self.cw, self.ch, self.n
        cols, rows = self.grid(w, h)
        g._texture("y", w, h, gpu.GL_R8, gpu.GL_RED, gpu.GL_UNSIGNED_BYTE, frame[:h], linear=True)
        g._texture("uv", w // 2, h // 2, gpu.GL_RG8, gpu.GL_RG, gpu.GL_UNSIGNED_BYTE, frame[h:])
        if getattr(g, "_ascii_renderer", None) is not self:  # a new setting: its tables, once
            r8 = (gpu.GL_R8, gpu.GL_RED, gpu.GL_UNSIGNED_BYTE)
            g._texture("ascii_atlas", n * cw, ch, *r8, self.atlas.transpose(1, 0, 2).reshape(ch, n * cw).copy())
            g._texture("ascii_atlas_c", n * cw // 2, ch // 2, *r8,
                       self.atlas_c.transpose(1, 0, 2).reshape(ch // 2, n * cw // 2).copy())
            g._texture("ascii_tabs", 256, 3, *r8, np.stack([self.idx_lut, self.fg_lut, np.zeros(256, np.uint8)]))
            g._ascii_renderer = self  # held, so a new renderer can't reuse this one's id() unnoticed
        if g._tex.get("ascii_cells", (0, None))[1] != (cols, rows, _GL_RGBA8):
            g._texture("ascii_cells", cols, rows, _GL_RGBA8, _GL_RGBA, gpu.GL_UNSIGNED_BYTE,
                       np.zeros((rows, cols, 4), np.uint8))
        g._texture("out_y", w, h, gpu.GL_R8, gpu.GL_RED, gpu.GL_UNSIGNED_BYTE, None)
        g._texture("out_uv", w // 2, h // 2, gpu.GL_RG8, gpu.GL_RG, gpu.GL_UNSIGNED_BYTE, None)
        fg = self.fg or (0, 0, 0)
        bg = self.bg or (0, 0, 0)
        for name, src, target, tw, th, fmt, dst in (
                ("ascii_cells", _CELLS, "ascii_cells", cols, rows, 0, None),
                ("ascii_luma", _LUMA, "out_y", w, h, gpu.GL_RED, out[:h]),
                ("ascii_chroma", _CHROMA, "out_uv", w // 2, h // 2, gpu.GL_RG, out[h:])):
            prog = g.program(name, _COMMON + src)
            prog.bind()
            g._bind(prog, 0, "yTex", "y")
            g._bind(prog, 1, "uvTex", "uv")
            g._bind(prog, 2, "tabs", "ascii_tabs")
            if name != "ascii_cells":
                g._bind(prog, 3, "cellTex", "ascii_cells")
                g._bind(prog, 4, "atlas", "ascii_atlas" if name == "ascii_luma" else "ascii_atlas_c")
            f.glUniform2i(prog.uniformLocation("size"), w, h)
            f.glUniform2i(prog.uniformLocation("cell"), cw, ch)
            f.glUniform1i(prog.uniformLocation("fgCell"), int(self.fg is None))
            f.glUniform1i(prog.uniformLocation("bgDim"), int(self.bg is None))
            f.glUniform3i(prog.uniformLocation("fg"), *fg)
            f.glUniform3i(prog.uniformLocation("bg"), *bg)
            f.glUniform1i(prog.uniformLocation("dimK"), DIM)
            g._draw(prog, target, tw, th, fmt, dst)
            prog.release()
        g._check("ascii")
        return out


_GL_RGBA, _GL_RGBA8 = 0x1908, 0x8058

_COMMON = """#version 330 core
uniform sampler2D yTex, uvTex, tabs, cellTex, atlas;
uniform ivec2 size, cell;
uniform int fgCell, bgDim, dimK;
uniform ivec3 fg, bg;
out vec4 o;
int px(float v) { return int(floor(v * 255.0 + 0.5)); }
int mixed(int b, int f, int a) { return (b * (255 - a) + f * a + 127) / 255; }
"""
# one fragment per cell: mean Y, U, V of the pixels inside the frame; the character (IDX_LUT) and
# the original-colour Y (FG_LUT) come from the 256 x 3 table texture
_CELLS = """
void main() {
    ivec2 c = ivec2(gl_FragCoord.xy);
    ivec2 p0 = c * cell, p1 = min(p0 + cell, size);
    int sy = 0;
    for (int y = p0.y; y < p1.y; ++y)
        for (int x = p0.x; x < p1.x; ++x) sy += px(texelFetch(yTex, ivec2(x, y), 0).r);
    ivec2 q0 = p0 / 2, q1 = p1 / 2;
    int su = 0, sv = 0;
    for (int y = q0.y; y < q1.y; ++y)
        for (int x = q0.x; x < q1.x; ++x) {
            vec2 t = texelFetch(uvTex, ivec2(x, y), 0).rg;
            su += px(t.r);
            sv += px(t.g);
        }
    int my = sy / ((p1.x - p0.x) * (p1.y - p0.y));
    int nc = (q1.x - q0.x) * (q1.y - q0.y);
    o = vec4(texelFetch(tabs, ivec2(my, 1), 0).r, float(su / nc) / 255.0, float(sv / nc) / 255.0,
             texelFetch(tabs, ivec2(my, 0), 0).r);
}
"""
_LUMA = """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 c = p / cell, l = p - c * cell;
    vec4 cv = texelFetch(cellTex, c, 0);
    int a = px(texelFetch(atlas, ivec2(px(cv.a) * cell.x + l.x, l.y), 0).r);
    int f = fgCell == 1 ? px(cv.r) : fg.x;
    int b = bgDim == 1 ? (px(texelFetch(yTex, p, 0).r) * dimK + 16 * (256 - dimK)) >> 8 : bg.x;
    o = vec4(float(mixed(b, f, a)) / 255.0, 0.0, 0.0, 1.0);
}
"""
_CHROMA = """
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy);
    ivec2 c = (2 * q) / cell, l = q - c * (cell / 2);
    vec4 cv = texelFetch(cellTex, c, 0);
    int a = px(texelFetch(atlas, ivec2(px(cv.a) * (cell.x / 2) + l.x, l.y), 0).r);
    ivec2 f = fgCell == 1 ? ivec2(px(cv.g), px(cv.b)) : fg.yz;
    ivec2 b = bg.yz;
    if (bgDim == 1) {
        vec2 t = texelFetch(uvTex, q, 0).rg;
        b = (ivec2(px(t.r), px(t.g)) * dimK + 128 * (256 - dimK)) >> 8;
    }
    o = vec4(float(mixed(b.x, f.x, a)) / 255.0, float(mixed(b.y, f.y, a)) / 255.0, 0.0, 1.0);
}
"""
