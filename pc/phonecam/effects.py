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

from . import depth, heat, looks
from .lut import Nv12Lut, NV12Tables


@dataclass(frozen=True)
class Slider:
    key: str
    label: str
    lo: float
    hi: float
    step: float  # one slider tick
    section: str
    band: str = ""  # colour mix: which colour band (the card shows one band's sliders at a time)
    prop: str = ""  # colour mix: "hue", "sat" or "lum"
    suffix: str = ""  # e.g. "°" for an angle (shown without a sign)
    spatial: bool = False  # works on pixels by position (grain, glow, zoom, ...), not baked into the colour table
    zero_label: str = ""  # shown instead of 0 (e.g. "Auto")
    level: str = "advanced"  # "simple" = shown in the Effects card's short view (set from SIMPLE below)
    hint: str = ""  # one plain line shown under a Simple slider

    def fmt(self, value: float) -> str:
        if not value and self.zero_label:
            return self.zero_label
        if self.suffix:
            return f"{value:.0f}{self.suffix}"
        if self.lo >= 0:
            return f"{value:.0f}"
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
# Colour mix (HSL): hue, saturation and luminance for 8 colour bands, centred (degrees on the
# hue circle of _MIX_TO_OPP below) where people expect them: not evenly spaced.
MIX_BANDS = [("red", "Red", 0), ("orange", "Orange", 30), ("yellow", "Yellow", 60), ("green", "Green", 120),
             ("aqua", "Aqua", 180), ("blue", "Blue", 240), ("purple", "Purple", 270), ("magenta", "Magenta", 300)]
MIX_PROPS = [("hue", "Hue"), ("sat", "Saturation"), ("lum", "Luminance")]
SLIDERS += [Slider(f"mix_{band}_{prop}", label, -100, 100, 1, "Colour mix", band, prop)
            for band, _name, _deg in MIX_BANDS for prop, label in MIX_PROPS]
# Colour grading: tint shadows / midtones / highlights (and everything) toward a hue, plus where
# the regions meet (balance) and how much they overlap (blending). Every default is 0.
GRADE_REGIONS = [("shadows", "Shadows"), ("midtones", "Midtones"), ("highlights", "Highlights"), ("global", "Global")]
SLIDERS += [Slider("grade_blending", "Blending", -100, 100, 1, "Colour grading"),
            Slider("grade_balance", "Balance", -100, 100, 1, "Colour grading")]
SLIDERS += [Slider(f"grade_{region}_{prop}", label, lo, hi, 1, "Colour grading", region, prop, suffix)
            for region, _name in GRADE_REGIONS
            for prop, label, lo, hi, suffix in (("hue", "Hue", 0, 360, "°"), ("sat", "Saturation", 0, 100, ""),
                                                ("lum", "Luminance", -100, 100, ""))]
# Film, detail and frame effects: per-frame passes (looks.LookProcessor on the GPU or CPU, and the
# zoom in the transform). Units follow the recipe table where it has them: Vignette negative =
# darker corners (-5..-20 in the recipes), Grain 12..45 = light..heavy, Grain size 20..30 = medium.
# Grain size 0 = automatic (the look's own size, or medium without a look).
SLIDERS += [Slider(key, label, lo, hi, 1, section, spatial=True) for key, label, lo, hi, section in [
    ('fx_grain', 'Grain', 0, 100, 'Film & light'),
    ('fx_grain_size', 'Grain size', 0, 100, 'Film & light'),
    ('fx_glow', 'Glow', 0, 100, 'Film & light'),
    ('fx_halation', 'Halation', 0, 100, 'Film & light'),
    ('fx_light_leaks', 'Light leaks', 0, 100, 'Film & light'),
    ('fx_vignette', 'Vignette', -100, 100, 'Film & light'),
    ('fx_sharpen', 'Sharpen', 0, 100, 'Detail'),
    ('fx_clarity', 'Clarity', -100, 100, 'Detail'),
    ('fx_chromatic_aberration', 'Chromatic aberration', 0, 100, 'Detail'),
    ('fx_zoom', 'Zoom', 0, 100, 'Frame'),
    ('fx_pan_x', 'Pan X', -100, 100, 'Frame'),
    ('fx_pan_y', 'Pan Y', -100, 100, 'Frame'),
]]
# Fisheye lens (lens.py): Strength (negative = pincushion) and the mode, 0 = Fill / 1 = Circle (shown as a
# Fill/Circle choice in the card, not a slider). A remap of the frame, so never in the colour table.
LENS_MODE_KEY = "fx_lens_mode"
SLIDERS += [Slider("fx_lens", "Strength", -100, 100, 1, "Lens", spatial=True, level="simple"),
            Slider(LENS_MODE_KEY, "Mode", 0, 1, 1, "Lens", spatial=True, level="simple")]
SLIDERS = [replace(sl, zero_label="Auto") if sl.key == "fx_grain_size" else sl for sl in SLIDERS]
# Heat (heat.py): a thermal-camera look baked last into the colour table. On/off and the palette
# are a switch and a list in the card; they are stored like sliders (0 = off / the first palette).
SLIDERS += [Slider("heat", "Heat", 0, 1, 1, heat.SECTION, level="simple"),
            Slider("heat_palette", "Palette", 0, len(heat.PALETTES) - 1, 1, heat.SECTION, level="simple"),
            Slider("heat_centre", "Centre", -100, 100, 1, heat.SECTION, level="simple"),
            Slider("heat_width", "Width", -100, 100, 1, heat.SECTION, level="simple"),
            Slider("heat_blend", "Blend", 0, 100, 1, heat.SECTION, level="simple")]
# ASCII (ascii_fx.py): the picture as text characters, a per-frame pass after the look's effects. A
# switch with its settings in the Simple view (ascii_panel.py); the lists and colours are stored like
# sliders (indices, packed 0xRRGGBB), the custom characters separately (effects/ascii_text).
SLIDERS += [Slider(key, label, lo, hi, 1 if key != "ascii_size" else 2, "ASCII", spatial=True, level="simple")
            for key, label, lo, hi in [
                ("ascii", "ASCII", 0, 1), ("ascii_size", "Size", -4, 24), ("ascii_chars", "Characters", 0, 3),
                ("ascii_colour", "Colour", 0, 3), ("ascii_fg", "Text colour", 0, 0xFFFFFF),
                ("ascii_background", "Background", 0, 2), ("ascii_bg", "Background colour", 0, 0xFFFFFF),
                ("ascii_invert", "Invert", 0, 1), ("ascii_contrast", "Contrast boost", 0, 100)]]
# Depth (depth.py): an AI depth map shown as colours or fog, after the look's effects. On/off, the mode, the
# palette and the fog colour are a switch and lists in the card; stored like sliders. Never in the colour table.
SLIDERS += [Slider(key, label, lo, hi, 1, depth.SECTION, spatial=True, level="simple") for key, label, lo, hi in [
    ("depth", "Depth", 0, 1), ("depth_mode", "Mode", 0, len(depth.MODES) - 1),
    ("depth_palette", "Palette", 0, len(depth.PALETTES) - 1), ("depth_blend", "Blend", 0, 100),
    ("depth_fog", "Fog", -100, 100), ("depth_distance", "Distance", -100, 100),
    ("depth_fog_colour", "Fog colour", 0, len(depth.FOG_COLOURS) - 1), ("depth_blur", "Blur", 0, 100)]]
# The Effects card's Simple view: these sliders, in this order, with a plain name and a one-line hint.
# Every other slider is "advanced" (behind the card's Advanced switch): a new effect stays Advanced
# until it gets a line here. Only the shown label changes; keys, settings and presets stay the same.
SIMPLE = {
    "exposure": ("Brightness", "Makes the picture lighter or darker"),
    "contrast": ("Contrast", "More or less punch between light and dark"),
    "temperature": ("Warmth", "Makes the picture warmer or cooler"),
    "saturation": ("Colour", "Stronger colours, or fade to black and white"),
    "fx_sharpen": ("Sharpen", "Crisper edges and fine detail"),
    "fx_vignette": ("Vignette", "Darker corners, or lighter ones"),
    "fx_zoom": ("Zoom", "Crops in toward the middle"),
    "fx_pan_x": ("Pan X", "Moves a zoomed-in picture left or right"),
    "fx_pan_y": ("Pan Y", "Moves a zoomed-in picture up or down"),
}
SLIDERS = [replace(sl, level="simple", label=SIMPLE[sl.key][0], hint=SIMPLE[sl.key][1]) if sl.key in SIMPLE else sl
           for sl in SLIDERS]
SIMPLE_KEYS = tuple(SIMPLE)
SLIDERS_BY_KEY = {s.key: s for s in SLIDERS}
SPATIAL_KEYS = frozenset(s.key for s in SLIDERS if s.spatial)


def advanced_in_use(adj: "Adjustments") -> bool:
    """True when a slider outside the Simple view is not 0 (the card says so while Advanced is hidden)."""
    return any(getattr(adj, sl.key) for sl in SLIDERS if sl.level != "simple")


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
    mix_red_hue: float = 0.0
    mix_red_sat: float = 0.0
    mix_red_lum: float = 0.0
    mix_orange_hue: float = 0.0
    mix_orange_sat: float = 0.0
    mix_orange_lum: float = 0.0
    mix_yellow_hue: float = 0.0
    mix_yellow_sat: float = 0.0
    mix_yellow_lum: float = 0.0
    mix_green_hue: float = 0.0
    mix_green_sat: float = 0.0
    mix_green_lum: float = 0.0
    mix_aqua_hue: float = 0.0
    mix_aqua_sat: float = 0.0
    mix_aqua_lum: float = 0.0
    mix_blue_hue: float = 0.0
    mix_blue_sat: float = 0.0
    mix_blue_lum: float = 0.0
    mix_purple_hue: float = 0.0
    mix_purple_sat: float = 0.0
    mix_purple_lum: float = 0.0
    mix_magenta_hue: float = 0.0
    mix_magenta_sat: float = 0.0
    mix_magenta_lum: float = 0.0
    grade_blending: float = 0.0
    grade_balance: float = 0.0
    grade_shadows_hue: float = 0.0
    grade_shadows_sat: float = 0.0
    grade_shadows_lum: float = 0.0
    grade_midtones_hue: float = 0.0
    grade_midtones_sat: float = 0.0
    grade_midtones_lum: float = 0.0
    grade_highlights_hue: float = 0.0
    grade_highlights_sat: float = 0.0
    grade_highlights_lum: float = 0.0
    grade_global_hue: float = 0.0
    grade_global_sat: float = 0.0
    grade_global_lum: float = 0.0
    fx_grain: float = 0.0
    fx_grain_size: float = 0.0
    fx_glow: float = 0.0
    fx_halation: float = 0.0
    fx_light_leaks: float = 0.0
    fx_vignette: float = 0.0
    fx_sharpen: float = 0.0
    fx_clarity: float = 0.0
    fx_chromatic_aberration: float = 0.0
    fx_zoom: float = 0.0
    fx_pan_x: float = 0.0
    fx_pan_y: float = 0.0
    fx_lens: float = 0.0
    fx_lens_mode: float = 0.0
    heat: float = 0.0
    heat_palette: float = 0.0
    heat_centre: float = 0.0
    heat_width: float = 0.0
    heat_blend: float = 0.0
    ascii: float = 0.0
    ascii_size: float = 0.0
    ascii_chars: float = 0.0
    ascii_colour: float = 0.0
    ascii_fg: float = 0.0
    ascii_background: float = 0.0
    ascii_bg: float = 0.0
    ascii_invert: float = 0.0
    ascii_contrast: float = 0.0
    depth: float = 0.0
    depth_mode: float = 0.0
    depth_palette: float = 0.0
    depth_blend: float = 0.0
    depth_fog: float = 0.0
    depth_distance: float = 0.0
    depth_fog_colour: float = 0.0
    depth_blur: float = 0.0

    @property
    def is_identity(self) -> bool:
        return not any(getattr(self, f.name) for f in fields(self))

    def colour_part(self) -> Adjustments:
        """Only the colour sliders (what goes into the colour table); the spatial ones at 0, and
        the Heat settings too while Heat is off (they are kept for when it is switched on)."""
        off = {k: 0.0 for k in heat.KEYS} if not self.heat else {}
        return replace(self, **{k: 0.0 for k in SPATIAL_KEYS}, **off)

    @property
    def has_spatial(self) -> bool:
        return any(getattr(self, k) for k in SPATIAL_KEYS)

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
    mix = colour_mix(a)
    grading = colour_grade(a)

    def apply(rgb: np.ndarray) -> np.ndarray:
        out = np.asarray(rgb, np.float32)
        if linear_on:
            out = looks.to_encoded(looks._shoulder(looks.to_linear(out) * gains))
        if curve is not None:
            out = looks.tone(out, curve)
        if lift:  # positive blacks also raise pure black (a matte lift the luma-ratio curve cannot do)
            out = looks.fade(out, black=lift)
        if mix is not None:
            out = mix(out)
        if vib:  # saturation that spares already-saturated colours
            amount = 1 + vib * 0.8 * (1 - (looks.max3(out) - looks.min3(out))) if vib > 0 else 1 + vib * 0.8
            y = looks.luma(out)[..., None]
            out = np.clip(y + (out - y) * np.float32(amount), 0, 1)
        if sat:
            out = looks.saturation(out, 1 + sat)
        if grading is not None:  # last, so a tint survives Saturation -100 (toned black & white)
            out = grading(out)
        return np.clip(out, 0, 1).astype(np.float32)

    return apply


# opponent colour space: luma plus a red-cyan (a) and yellow-blue (b) axis; hue = atan2(b, a)
# puts red at 0, yellow at 60, green at 120, ... degrees, and rotating (a, b) keeps luma
_TO_OPP = np.array([[looks._KR, looks._KG, looks._KB], [1.0, -0.5, -0.5], [0.0, 0.75 ** 0.5, -(0.75 ** 0.5)]],
                   np.float32)
_FROM_OPP = np.linalg.inv(_TO_OPP).astype(np.float32)
MIX_HUE_DEG = 30.0  # hue +-100 = +-30 degrees
_NEUTRAL = 0.08  # chroma below which greys are protected (ramps smoothly to full at this value)


def colour_mix(a: Adjustments):
    """The colour-mix step for `a`, or None when no band is adjusted. Each pixel is weighted between
    the two nearest band centres (weights add up to 1, so there are no seams and equal shifts on
    every band are one global hue rotation); greys are left alone."""
    vals = np.array([[getattr(a, f"mix_{band}_{p}") / 100 for p, _ in MIX_PROPS] for band, _, _ in MIX_BANDS],
                    np.float32)
    if not vals.any():
        return None
    centres = np.array([deg for _, _, deg in MIX_BANDS] + [360.0], np.float32)
    vals = np.concatenate([vals, vals[:1]])  # wrap: magenta -> red
    span = np.diff(centres)

    def apply(rgb: np.ndarray) -> np.ndarray:
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        (m00, m01, m02), (m10, m11, m12), (m20, m21, m22) = _TO_OPP
        y, ca, cb = m00 * r + m01 * g + m02 * b, m10 * r + m11 * g + m12 * b, m20 * r + m21 * g + m22 * b
        chroma = np.sqrt(ca * ca + cb * cb)
        hue = np.degrees(np.arctan2(cb, ca)) % 360
        i = np.clip(np.searchsorted(centres, hue, side="right") - 1, 0, len(span) - 1)
        t = ((hue - centres[i]) / span[i])[..., None]
        d = vals[i] * (1 - t) + vals[i + 1] * t  # (..., 3): hue, sat, lum for this pixel
        k = np.clip(chroma / _NEUTRAL, 0, 1)
        k = k * k * (3 - 2 * k)  # smooth ramp from greys (0) to colours (1)
        theta = np.radians(d[..., 0] * MIX_HUE_DEG) * k
        gain = 1 + d[..., 1] * k
        cos, sin = np.cos(theta) * gain, np.sin(theta) * gain
        y2, ca2, cb2 = y * (1 + 0.5 * d[..., 2] * k), ca * cos - cb * sin, ca * sin + cb * cos
        out = np.empty(rgb.shape, np.float32)
        for c in range(3):
            out[..., c] = _FROM_OPP[c, 0] * y2 + _FROM_OPP[c, 1] * ca2 + _FROM_OPP[c, 2] * cb2
        out = np.maximum(out, 0)  # out of gamut below 0: clip; above 1: roll toward white
        over = np.maximum(looks.max3(out) - 1.0, 0)
        return np.clip(out + over * (1 - out), 0, 1).astype(np.float32)

    return apply


GRADE_CHROMA = 0.2  # tint strength (opponent chroma) at saturation 100
GRADE_LUM = 0.045  # luminance shift of a region at +-100 (small enough to never reverse tones)
GRADE_GLOBAL_LUM = 0.1


def grade_weights(y: np.ndarray, blending: float = 0.0, balance: float = 0.0):
    """(shadows, midtones, highlights) weights for luma `y`; they add up to 1 everywhere.
    Balance moves the crossover (positive = more of the image counts as highlights);
    blending widens (+) or narrows (-) the overlap."""
    m = 0.5 - 0.3 * balance
    w = 0.30 + 0.15 * blending  # 0.15 .. 0.45

    def smooth(e0, e1, x):
        t = np.clip((x - e0) / (e1 - e0), 0, 1)
        return t * t * (3 - 2 * t)

    ws = 1 - smooth(m - w, m, y)
    wh = smooth(m, m + w, y)
    return ws, 1 - ws - wh, wh


def colour_grade(a: Adjustments):
    """The colour-grading step for `a`, or None when no region has saturation or luminance."""
    regions = [(getattr(a, f"grade_{r}_hue"), getattr(a, f"grade_{r}_sat") / 100,
                getattr(a, f"grade_{r}_lum") / 100) for r, _ in GRADE_REGIONS]
    if not any(sat or lum for _, sat, lum in regions):
        return None
    tints = [(GRADE_CHROMA * sat * np.cos(np.radians(h)), GRADE_CHROMA * sat * np.sin(np.radians(h)))
             for h, sat, _ in regions]
    (_, _, ls), (_, _, lm), (_, _, lh), (_, _, lg) = regions
    blending, balance = a.grade_blending / 100, a.grade_balance / 100

    def apply(rgb: np.ndarray) -> np.ndarray:
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        (m00, m01, m02), (m10, m11, m12), (m20, m21, m22) = _TO_OPP
        y, ca, cb = m00 * r + m01 * g + m02 * b, m10 * r + m11 * g + m12 * b, m20 * r + m21 * g + m22 * b
        ws, wm, wh = grade_weights(y, blending, balance)
        keep_black = np.clip(y / 0.06, 0, 1)  # pure black stays black
        for wgt, (ta, tb) in zip((ws, wm, wh, 1.0), tints):
            if ta or tb:
                ca = ca + wgt * keep_black * np.float32(ta)
                cb = cb + wgt * keep_black * np.float32(tb)
        y2 = y + GRADE_LUM * (ws * ls + wm * lm + wh * lh) + GRADE_GLOBAL_LUM * lg * y
        out = np.empty(rgb.shape, np.float32)
        for c in range(3):
            out[..., c] = _FROM_OPP[c, 0] * y2 + _FROM_OPP[c, 1] * ca + _FROM_OPP[c, 2] * cb
        out = np.maximum(out, 0)
        over = np.maximum(looks.max3(out) - 1.0, 0)
        return np.clip(out + over * (1 - out), 0, 1).astype(np.float32)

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


# -- film, detail and frame sliders combined with the look ------------------------------------

GRAIN_MAX = 0.047  # Grain 100 (the B&W look's 0.021 is about the recipe's 45)
GLOW_MAX = 0.6
HALATION_MAX = 1.0
VIGNETTE_MAX = 0.8  # Vignette -100 (darker corners)
SHARPEN_MAX = 1.0
CLARITY_MAX = 0.35  # stronger shows dark halos around edges
ABERRATION_MAX = 0.008  # radial scale of the colour planes: ~4 chroma px (8 px) at the 1080p edges
ZOOM_MAX = 3.0


def film_effects(look, look_strength: float, adj: Adjustments):
    """The optical effects for a frame: the look's own (scaled by its strength) plus the sliders
    on top, as one looks.Effects; None when there are none. Without a look the sliders still work."""
    e = look.effects if (look is not None and look_strength > 0) else looks.Effects()
    s = look_strength if look is not None else 0.0
    look_grain = e.grain * s
    slider_grain = adj.fx_grain / 100 * GRAIN_MAX
    grain = look_grain + slider_grain
    chroma_grain = (look_grain * e.chroma_grain + slider_grain * 0.25) / grain if grain else 0.0
    if adj.fx_grain_size:
        grain_size = 0.5 + adj.fx_grain_size / 100 * 3.0  # 25 = 1.25 px at 1080p (medium)
    else:
        grain_size = e.grain_size if look_grain else 1.2
    look_glow = e.glow * s
    fx = looks.Effects(
        grain=grain, grain_size=grain_size, chroma_grain=chroma_grain,
        vignette=e.vignette * s - adj.fx_vignette / 100 * VIGNETTE_MAX,
        glow=look_glow + adj.fx_glow / 100 * GLOW_MAX,
        glow_threshold=e.glow_threshold if look_glow else 0.6,
        glow_radius=e.glow_radius if look_glow else 0.03,
        glow_tint=e.glow_tint if look_glow else (0.0, 0.0),
        halation=e.halation * s + adj.fx_halation / 100 * HALATION_MAX,
        halation_threshold=e.halation_threshold,
        sharpen=e.sharpen * s + adj.fx_sharpen / 100 * SHARPEN_MAX,
        clarity=adj.fx_clarity / 100 * CLARITY_MAX,
        chromatic_aberration=adj.fx_chromatic_aberration / 100 * ABERRATION_MAX,
        light_leaks=adj.fx_light_leaks / 100 * 0.75,
    )
    on = (fx.grain, fx.vignette, fx.glow, fx.halation, fx.sharpen, fx.clarity, fx.chromatic_aberration, fx.light_leaks)
    return fx if any(on) else None


def film_processor(look, look_strength: float, adj: Adjustments, seed: int | None = None):
    """A looks.LookProcessor for film_effects (colour is in the colour table), or None."""
    fx = film_effects(look, look_strength, adj)
    if fx is None:
        return None
    name = look.name if (look is not None and look_strength > 0) else "Effects"
    key = look.key if (look is not None and look_strength > 0) else "effects"
    return looks.LookProcessor(looks.Look(key, name, _no_grade, fx), 1.0, seed=seed, colour=False)


def _no_grade(rgb):
    return rgb


def zoom_crop(adj: Adjustments, w: int, h: int) -> tuple[int, int, int, int] | None:
    """(x, y, cw, ch) of the region Zoom & Pan show (even numbers, inside the frame), or None at 1x."""
    if not adj.fx_zoom:
        return None
    z = 1 + adj.fx_zoom / 100 * (ZOOM_MAX - 1)
    cw = max(2, int(w / z) // 2 * 2)
    ch = max(2, int(h / z) // 2 * 2)
    x = round((w - cw) / 2 * (1 + adj.fx_pan_x / 100)) // 2 * 2
    y = round((h - ch) / 2 * (1 + adj.fx_pan_y / 100)) // 2 * 2
    return min(max(0, x), w - cw), min(max(0, y), h - ch), cw, ch
