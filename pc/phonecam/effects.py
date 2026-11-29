"""Live effects for the virtual camera: slider adjustments applied to every output frame.

The colour sliders (light & tone, white balance, vibrance, saturation) are all per-pixel, so
together they become one colour function, baked into an NV12 table (lut.py) exactly like a
look's grade. Per frame that is one table pass (~4 ms at 1080p) however many sliders are set;
moving a slider re-bakes the table on a worker thread. All sliders at 0 = no stage at all.

Units follow the user's recipe table: exposure in stops, everything else -100..+100.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace

import numpy as np

from . import looks
from .lut import Nv12Lut, NV12Tables


@dataclass(frozen=True)
class Slider:
    key: str
    label: str
    lo: float
    hi: float
    step: float  # one slider tick
    section: str

    def fmt(self, value: float) -> str:
        if self.step < 1:
            return f"{value:+.2f}" if value else "0.00"
        return f"{value:+.0f}" if value else "0"


SLIDERS = [
    Slider("exposure", "Exposure", -3.0, 3.0, 0.01, "Light & tone"),
    Slider("contrast", "Contrast", -100, 100, 1, "Light & tone"),
    Slider("highlights", "Highlights", -100, 100, 1, "Light & tone"),
    Slider("shadows", "Shadows", -100, 100, 1, "Light & tone"),
    Slider("whites", "Whites", -100, 100, 1, "Light & tone"),
    Slider("blacks", "Blacks", -100, 100, 1, "Light & tone"),
    Slider("temperature", "Temperature", -100, 100, 1, "Colour"),
    Slider("tint", "Tint", -100, 100, 1, "Colour"),
    Slider("vibrance", "Vibrance", -100, 100, 1, "Colour"),
    Slider("saturation", "Saturation", -100, 100, 1, "Colour"),
]
SLIDERS_BY_KEY = {s.key: s for s in SLIDERS}


@dataclass(frozen=True)
class Adjustments:
    exposure: float = 0.0
    contrast: float = 0.0
    highlights: float = 0.0
    shadows: float = 0.0
    whites: float = 0.0
    blacks: float = 0.0
    temperature: float = 0.0
    tint: float = 0.0
    vibrance: float = 0.0
    saturation: float = 0.0

    @property
    def is_identity(self) -> bool:
        return not any(getattr(self, f.name) for f in fields(self))

    def with_value(self, key: str, value: float) -> Adjustments:
        s = SLIDERS_BY_KEY[key]
        return replace(self, **{key: float(min(s.hi, max(s.lo, value)))})


def tone_points(a: Adjustments) -> list[tuple[float, float]]:
    """Control points of the luminance curve for contrast, highlights, shadows, whites, blacks."""
    c, hi, sh, wh, bl = (v / 100 for v in (a.contrast, a.highlights, a.shadows, a.whites, a.blacks))
    xs = [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
    ys = list(xs)
    # contrast: an S around mid grey (negative flattens it)
    ys[1] -= 0.04 * c
    ys[2] -= 0.08 * c
    ys[4] += 0.08 * c
    ys[5] += 0.04 * c
    # shadows / highlights: the quarter tones
    ys[1] += 0.05 * sh
    ys[2] += 0.12 * sh
    ys[4] += 0.12 * hi
    ys[5] += 0.05 * hi
    # blacks / whites: the ends of the range
    ys[1] += 0.05 * bl
    ys[6] -= 0.08 * max(-wh, 0)
    ys[5] += 0.05 * wh
    ys = np.maximum.accumulate(np.clip(ys, 0.0, 1.0))
    return list(zip(xs, ys.tolist()))


def grade(a: Adjustments):
    """The colour function for `a`, on gamma-encoded R'G'B' in [0, 1] (shape (..., 3))."""
    curve_on = any((a.contrast, a.highlights, a.shadows, a.whites, a.blacks))
    curve = looks.monotone_curve(tone_points(a)) if curve_on else None
    t, m = a.temperature / 100, a.tint / 100
    vib, sat = a.vibrance / 100, a.saturation / 100
    lift = np.float32(0.08 * max(a.blacks, 0) / 100)

    # white balance and exposure are both gains in linear light: one round trip, one shoulder.
    # Warmer = more red, less blue; positive tint = magenta (less green). Grey keeps its level.
    gains = np.array([2.0 ** (0.6 * t), 2.0 ** (-0.4 * m), 2.0 ** (-0.6 * t)], np.float32)
    gains /= gains @ np.array([looks._KR, looks._KG, looks._KB], np.float32)
    gains *= np.float32(2.0 ** a.exposure)
    linear_on = bool(t or m or a.exposure)

    def apply(rgb: np.ndarray) -> np.ndarray:
        out = np.asarray(rgb, np.float32)
        if linear_on:
            out = looks.to_encoded(looks._shoulder(looks.to_linear(out) * gains))
        if curve is not None:
            out = looks.tone(out, curve)
        if lift:  # positive blacks also raise pure black (a matte lift the luma-ratio curve cannot do)
            out = looks.fade(out, black=lift)
        if vib:  # saturation that spares already-saturated colours
            amount = 1 + vib * 0.8 * (1 - (looks.max3(out) - looks.min3(out))) if vib > 0 else 1 + vib * 0.8
            y = looks.luma(out)[..., None]
            out = np.clip(y + (out - y) * np.float32(amount), 0, 1)
        if sat:
            out = looks.saturation(out, 1 + sat)
        return np.clip(out, 0, 1).astype(np.float32)

    return apply


class _GradeFn:
    """Adapter so Nv12Lut bakes the grade exactly (it only calls apply_rgb)."""

    title = "Effects"

    def __init__(self, fn):
        self._fn = fn

    def apply_rgb(self, rgb: np.ndarray) -> np.ndarray:
        flat = np.asarray(rgb, np.float32).reshape(-1, 3)
        out = np.empty_like(flat)
        step = 1 << 18
        for i in range(0, len(flat), step):
            out[i:i + step] = self._fn(flat[i:i + step])
        return out.reshape(np.shape(rgb))


def bake(a: Adjustments) -> NV12Tables | None:
    """The NV12 tables for `a`, or None when nothing is adjusted (the pipeline skips the stage)."""
    if a.is_identity:
        return None
    return Nv12Lut(_GradeFn(grade(a)), "Effects").tables(1.0)
