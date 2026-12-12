"""Heat: a thermal-camera look. The picture's brightness is mapped to a heat palette.

It is a look, not a temperature: a phone camera sees light, so bright = "hot".

Heat is a colour function, so it is baked into the one colour table (colour.ColourBaker), as the
last colour step after the LUT, the look's colours and the effects colour sliders. Per frame it
costs nothing extra. The palettes change hue fast along luma (a narrow Width squeezes a whole
palette into a few luma codes), which the fast bake's 81 luma knots can't follow, so this step is
evaluated at every one of the 256 luma levels of the table (`bake_tables`): the chain before it is
still evaluated at the knots and interpolated, exactly as without Heat.

Settings (effects.Adjustments, all 0 = default):
- heat: 0 off, 1 on;
- heat_palette: index into PALETTES;
- heat_centre -100..100: which brightness sits in the middle of the palette (0 = mid grey);
- heat_width -100..100: how wide a brightness band spans the palette (0 = black to white,
  -100 = a tenth of that, +100 = twice: softer);
- heat_blend 0..100: how much of the original picture shows through (0 = only the palette).
"""
from __future__ import annotations

import numpy as np

from .lut import _CB, Y_KNOTS, NV12Tables, _to_u8, rgb_to_yuv, yuv_to_rgb

SECTION = "Heat"
KEYS = ("heat", "heat_palette", "heat_centre", "heat_width", "heat_blend")
HINT = "Brightness shown as heat colours: bright parts look hot. It is a look, not a real temperature."

# BT.709 luma weights (gamma-encoded R'G'B', as the rest of the colour chain)
_KR, _KB = 0.2126, 0.0722
_KG = 1.0 - _KR - _KB

# (name, stops): stops are (position 0..1, (r, g, b) gamma-encoded 0..1), positions increasing.
PALETTES: list[tuple[str, tuple[tuple[float, tuple[float, float, float]], ...]]] = [
    ("Heat", ((0.00, (0.00, 0.00, 0.00)), (0.22, (0.36, 0.02, 0.52)), (0.45, (0.86, 0.06, 0.16)),
              (0.65, (1.00, 0.50, 0.00)), (0.84, (1.00, 0.90, 0.10)), (1.00, (1.00, 1.00, 1.00)))),
    ("Ironbow", ((0.00, (0.00, 0.00, 0.08)), (0.14, (0.05, 0.02, 0.46)), (0.33, (0.52, 0.00, 0.62)),
                 (0.52, (0.90, 0.22, 0.20)), (0.70, (0.99, 0.55, 0.02)), (0.88, (1.00, 0.86, 0.30)),
                 (1.00, (1.00, 1.00, 0.88)))),
    ("Rainbow", ((0.00, (0.10, 0.00, 0.40)), (0.16, (0.00, 0.10, 1.00)), (0.34, (0.00, 0.85, 1.00)),
                 (0.50, (0.00, 0.85, 0.15)), (0.66, (1.00, 0.95, 0.00)), (0.83, (1.00, 0.45, 0.00)),
                 (1.00, (0.90, 0.00, 0.00)))),
    ("White-hot", ((0.00, (0.00, 0.00, 0.00)), (1.00, (1.00, 1.00, 1.00)))),
    ("Black-hot", ((0.00, (1.00, 1.00, 1.00)), (1.00, (0.00, 0.00, 0.00)))),
]
NAMES = [name for name, _ in PALETTES]
_SAMPLES = 1024  # palette resolution: finer than any 8-bit step even at the narrowest width
MIN_WIDTH = 0.1  # Width -100: the palette spans a tenth of the brightness range (~22 luma codes)


def palette_table(index: int, samples: int = _SAMPLES) -> np.ndarray:
    """The palette as (samples, 3) float32 R'G'B', linear between its stops."""
    _name, stops = PALETTES[int(index) % len(PALETTES)]
    pos = np.array([p for p, _ in stops], np.float64)
    rgb = np.array([c for _, c in stops], np.float64)
    t = np.linspace(0.0, 1.0, samples)
    return np.stack([np.interp(t, pos, rgb[:, c]) for c in range(3)], -1).astype(np.float32)


def band(centre: float, width: float) -> tuple[float, float]:
    """(low, high) brightness 0..1 that spans the palette for the slider values (-100..100 each)."""
    c = 0.5 + 0.5 * centre / 100
    w = width / 100
    span = 1 + w * (1 - MIN_WIDTH) if w < 0 else 1 + w
    return c - span / 2, c + span / 2


def heat_fn(adj):
    """The Heat colour function for `adj` (effects.Adjustments) on R'G'B' (..., 3), or None when off."""
    if not adj.heat:
        return None
    table = palette_table(int(adj.heat_palette))
    lo, hi = band(adj.heat_centre, adj.heat_width)
    blend = np.float32(adj.heat_blend / 100)
    scale = np.float32((_SAMPLES - 1) / (hi - lo))

    def apply(rgb: np.ndarray) -> np.ndarray:
        rgb = np.asarray(rgb, np.float32)
        y = rgb[..., 0] * np.float32(_KR) + rgb[..., 1] * np.float32(_KG) + rgb[..., 2] * np.float32(_KB)
        x = np.clip((y - np.float32(lo)) * scale, 0, _SAMPLES - 1)
        i = np.minimum(x.astype(np.int32), _SAMPLES - 2)
        f = (x - i)[..., None]
        out = table[i] * (1 - f) + table[i + 1] * f
        if blend:
            out += blend * (rgb - out)
        return out

    return apply


_full_rgb: np.ndarray | None = None


def _table_rgb() -> np.ndarray:
    """R'G'B' of every table entry (levels, levels, 256, 3): shared, read-only."""
    global _full_rgb
    if _full_rgb is None:
        levels = 1 << _CB
        step = 256 / levels
        centres = np.arange(levels, dtype=np.float32) * step + (step - 1) / 2
        u, v, y = np.meshgrid(centres, centres, np.arange(256, dtype=np.float32), indexing="ij")
        rgb = yuv_to_rgb(y, u, v)
        rgb.flags.writeable = False
        _full_rgb = rgb
    return _full_rgb


def bake_tables(graded: np.ndarray, knots: np.ndarray, fn) -> NV12Tables:
    """The colour table for colours already graded at the knots (`graded`, at `knots` =
    lut.knot_rgb()) followed by `fn` evaluated exactly at every table entry.

    The graded colours are spread to all 256 luma levels as the fast bake does (the change they
    make is interpolated linearly between the knots), then `fn` runs on every entry."""
    rgb = _table_rgb()
    delta = np.clip(graded, 0, 1) - knots  # (levels, levels, knots, 3): R'G'B' change at the knots
    k = np.clip(np.searchsorted(Y_KNOTS, np.arange(256), side="right") - 1, 0, len(Y_KNOTS) - 2)
    t = ((np.arange(256) - Y_KNOTS[k]) / (Y_KNOTS[k + 1] - Y_KNOTS[k])).astype(np.float32)[:, None]
    pre = rgb + delta[:, :, k] * (1 - t) + delta[:, :, k + 1] * t
    out = np.clip(fn(np.clip(pre, 0, 1)), 0, 1)
    yuv = _to_u8(rgb_to_yuv(out)).reshape(-1, 3)
    luma = np.ascontiguousarray(yuv[:, 0])
    chroma = (yuv[:, 1].astype("<u2") | (yuv[:, 2].astype("<u2") << 8)).astype("<u2")
    return NV12Tables(luma, chroma)

