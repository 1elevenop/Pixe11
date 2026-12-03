"""Built-in film looks: a colour grade baked into the NV12 LUT tables (lut.py) plus the optical
effects a LUT cannot do (grain, vignette, glow/bloom, halation, sharpening), applied per frame.

A look's colour part is a function on gamma-encoded R'G'B' in [0, 1] (shape (..., 3)). It is
evaluated exactly at every point of the baked table (no 3D-grid interpolation), so it is as
precise as the NV12 table itself (see lut.py). The colour building blocks below work in linear
light where physics says so (white balance, exposure) and on encoded values where a colourist
would (curves, fades, split toning, saturation).

Per frame (NV12, in place on a copy): colour table -> glow/halation -> sharpening -> vignette ->
grain. Grain is last so it is not blurred or vignetted away, like real grain on the print.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import av
from av.video.reformatter import VideoReformatter
import numpy as np

from .lut import _MAX_THREADS, Nv12Lut, NV12Tables, _executor

_KR, _KB = 0.2126, 0.0722
_KG = 1.0 - _KR - _KB
GAMMA = 2.2


# -- colour building blocks (vectorised, (..., 3) float arrays in [0, 1]) -------------------


def luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * _KR + rgb[..., 1] * _KG + rgb[..., 2] * _KB


def max3(rgb: np.ndarray) -> np.ndarray:
    """Per-pixel max of the three channels, (..., 1); much faster than .max(axis=-1) on (N, 3)."""
    return np.maximum(np.maximum(rgb[..., 0:1], rgb[..., 1:2]), rgb[..., 2:3])


def min3(rgb: np.ndarray) -> np.ndarray:
    return np.minimum(np.minimum(rgb[..., 0:1], rgb[..., 1:2]), rgb[..., 2:3])


def to_linear(rgb: np.ndarray) -> np.ndarray:
    return np.power(np.clip(rgb, 0, 1), GAMMA)


def to_encoded(lin: np.ndarray) -> np.ndarray:
    return np.power(np.clip(lin, 0, 1), 1 / GAMMA)


def _shoulder(lin: np.ndarray, knee: float = 0.8) -> np.ndarray:
    """Roll linear values above `knee` smoothly into 1, like film/print. Compresses the
    brightest channel and scales the others by the same factor, so bright colours keep their
    hue (a per-channel shoulder would turn bright skin yellow as red saturates first)."""
    peak = max3(lin)
    over = np.maximum(peak - knee, 0)
    target = np.where(peak > knee, knee + (1 - knee) * (1 - np.exp(-over / (1 - knee))), peak)
    return lin * np.where(peak > 1e-6, target / np.maximum(peak, 1e-6), 1.0)


def white_balance(rgb: np.ndarray, r: float = 1.0, g: float = 1.0, b: float = 1.0) -> np.ndarray:
    """Channel gains in linear light (a colour-temperature / tint shift), normalised so mid
    grey keeps its brightness; highlights pushed past white roll off with their hue intact."""
    gains = np.array([r, g, b], np.float32)
    gains /= gains @ np.array([_KR, _KG, _KB], np.float32)
    return to_encoded(_shoulder(to_linear(rgb) * gains))


def exposure(rgb: np.ndarray, stops: float) -> np.ndarray:
    return to_encoded(_shoulder(to_linear(rgb) * np.float32(2.0 ** stops)))


def monotone_curve(points: list[tuple[float, float]]) -> Callable[[np.ndarray], np.ndarray]:
    """A smooth monotone tone curve through `points` (Fritsch-Carlson cubic Hermite), as an
    exact function sampled into a dense 4096-entry table."""
    xs = np.array([p[0] for p in points], np.float64)
    ys = np.array([p[1] for p in points], np.float64)
    if np.any(np.diff(xs) <= 0):
        raise ValueError("curve x values must increase")
    d = np.diff(ys) / np.diff(xs)
    m = np.empty_like(ys)
    m[0], m[-1] = d[0], d[-1]
    m[1:-1] = np.where(d[:-1] * d[1:] > 0, (d[:-1] + d[1:]) / 2, 0.0)
    for k in range(len(d)):  # Fritsch-Carlson: keep it monotone
        if d[k] == 0:
            m[k] = m[k + 1] = 0.0
            continue
        a, b = m[k] / d[k], m[k + 1] / d[k]
        s = a * a + b * b
        if s > 9:
            t = 3 / np.sqrt(s)
            m[k], m[k + 1] = t * a * d[k], t * b * d[k]
    grid = np.linspace(0, 1, 4096)
    k = np.clip(np.searchsorted(xs, grid, side="right") - 1, 0, len(xs) - 2)
    h = xs[k + 1] - xs[k]
    t = (grid - xs[k]) / h
    t2, t3 = t * t, t * t * t
    table = ((2 * t3 - 3 * t2 + 1) * ys[k] + (t3 - 2 * t2 + t) * h * m[k]
             + (-2 * t3 + 3 * t2) * ys[k + 1] + (t3 - t2) * h * m[k + 1]).astype(np.float32)

    def apply(x: np.ndarray) -> np.ndarray:
        return np.interp(np.clip(x, 0, 1), grid, table).astype(np.float32)

    return apply


def tone(rgb: np.ndarray, curve: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """Apply a tone curve to luminance only and carry the colour along (keeps hues, unlike a
    per-channel curve which shifts them)."""
    y = luma(rgb)
    y2 = curve(y)
    ratio = np.where(y > 1e-4, y2 / np.maximum(y, 1e-4), 1.0)[..., None]
    out = rgb * ratio
    # bright saturated colours can exceed 1: roll them toward white instead of clipping hue
    over = np.maximum(max3(out) - 1.0, 0)
    return np.clip(out + over * (1 - out), 0, 1)


def channel_curves(rgb: np.ndarray, r=None, g=None, b=None) -> np.ndarray:
    out = rgb.copy()
    for i, c in enumerate((r, g, b)):
        if c is not None:
            out[..., i] = c(rgb[..., i])
    return out


def fade(rgb: np.ndarray, black: float = 0.0, white: float = 1.0) -> np.ndarray:
    """Matte print: lift the black point, lower the white point."""
    return black + (white - black) * rgb


def saturation(rgb: np.ndarray, amount: float) -> np.ndarray:
    y = luma(rgb)[..., None]
    return np.clip(y + (rgb - y) * amount, 0, 1)


def split_tone(rgb: np.ndarray, shadows=(0.5, 0.5, 0.5), highlights=(0.5, 0.5, 0.5),
               shadow_amount: float = 0.0, highlight_amount: float = 0.0, balance: float = 0.5) -> np.ndarray:
    """Tint shadows and highlights toward a colour (given as an RGB 'paper' colour; 0.5 grey =
    no tint), weighted smoothly by luminance; `balance` moves the crossover."""
    y = luma(rgb)[..., None]
    ws = np.clip(1 - y / max(balance, 1e-3), 0, 1) ** 1.5
    wh = np.clip((y - balance) / max(1 - balance, 1e-3), 0, 1) ** 1.5
    sh = np.array(shadows, np.float32) - 0.5
    hi = np.array(highlights, np.float32) - 0.5
    return np.clip(rgb + ws * shadow_amount * sh * 2 + wh * highlight_amount * hi * 2, 0, 1)


def _rgb_to_hsv(rgb: np.ndarray):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = rgb.max(axis=-1)
    mn = rgb.min(axis=-1)
    d = mx - mn
    safe = np.where(d > 1e-6, d, 1.0)
    h = np.where(mx == r, ((g - b) / safe) % 6, np.where(mx == g, (b - r) / safe + 2, (r - g) / safe + 4))
    h = np.where(d > 1e-6, h * 60.0, 0.0)
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)
    return h, s, mx


def _hsv_to_rgb(h, s, v):
    h = (h % 360) / 60.0
    i = np.floor(h).astype(np.int32) % 6
    f = h - np.floor(h)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    choices = [
        np.stack([v, t, p], -1), np.stack([q, v, p], -1), np.stack([p, v, t], -1),
        np.stack([p, q, v], -1), np.stack([t, p, v], -1), np.stack([v, p, q], -1),
    ]
    out = np.zeros(h.shape + (3,), np.float32)
    for k, c in enumerate(choices):
        out = np.where((i == k)[..., None], c, out)
    return out


def hue_tweak(rgb: np.ndarray, centre: float, width: float, shift: float = 0.0, sat: float = 1.0,
              value: float = 1.0) -> np.ndarray:
    """Selective colour: for hues near `centre` (degrees, smooth cosine window of half-width
    `width`), rotate the hue by `shift`, scale saturation by `sat` and brightness by `value`.
    Weighted by the colour's own saturation so greys never change."""
    h, s, v = _rgb_to_hsv(rgb)
    dist = np.abs(((h - centre) + 180) % 360 - 180)
    w = np.where(dist < width, 0.5 * (1 + np.cos(np.pi * dist / width)), 0.0) * np.clip(s * 3, 0, 1)
    h2 = h + shift * w
    s2 = np.clip(s * (1 + (sat - 1) * w), 0, 1)
    v2 = np.clip(v * (1 + (value - 1) * w), 0, 1)
    return _hsv_to_rgb(h2, s2, v2).astype(np.float32)


def mono(rgb: np.ndarray, weights=(0.30, 0.59, 0.11)) -> np.ndarray:
    """Black and white through a colour filter: `weights` is the film/filter channel response."""
    w = np.array(weights, np.float32)
    y = np.clip(rgb @ (w / w.sum()), 0, 1)
    return np.repeat(y[..., None], 3, axis=-1)


# -- looks -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Effects:
    """Optical effects, all 0 = off. Amounts are at 100 % strength."""
    grain: float = 0.0          # luminance grain amplitude (fraction of full scale at mid grey)
    grain_size: float = 1.0     # grain blob size in pixels at 1080p (scales with frame height)
    chroma_grain: float = 0.0   # colour-dye grain, relative to `grain`
    vignette: float = 0.0       # corner darkening (0..1)
    glow: float = 0.0           # soft bloom from bright areas (screen blend)
    glow_threshold: float = 0.6
    glow_radius: float = 0.03   # fraction of frame height
    glow_tint: tuple[float, float] = (0.0, 0.0)  # (U, V) push of the glow, -1..1
    halation: float = 0.0       # red-orange glow around strong highlights (CineStill)
    halation_threshold: float = 0.78
    sharpen: float = 0.0        # unsharp mask amount (digital cameras)
    clarity: float = 0.0        # mid-tone local contrast (a wide unsharp mask); negative softens
    chromatic_aberration: float = 0.0  # colour fringes toward the corners: radial chroma shift (fraction of the frame)
    light_leaks: float = 0.0    # a warm leak drifting along the frame edge


@dataclass(frozen=True)
class Look:
    key: str
    name: str
    grade: Callable[[np.ndarray], np.ndarray] = field(repr=False)
    effects: Effects = Effects()
    note: str = ""


def _gold200(rgb):
    rgb = white_balance(rgb, 1.10, 1.02, 0.84)  # warm, golden daylight
    rgb = tone(rgb, monotone_curve([(0, 0.035), (0.18, 0.15), (0.5, 0.53), (0.82, 0.86), (1, 0.975)]))
    rgb = hue_tweak(rgb, 115, 55, shift=-14, sat=0.85)   # greens toward olive/yellow
    rgb = hue_tweak(rgb, 25, 40, sat=1.07, value=1.02)    # rich oranges, warm skin
    rgb = hue_tweak(rgb, 210, 45, sat=0.9)               # calmer blue skies
    rgb = saturation(rgb, 1.08)
    return split_tone(rgb, shadows=(0.58, 0.5, 0.42), highlights=(0.62, 0.56, 0.4),
                      shadow_amount=0.10, highlight_amount=0.10)


def _portra400(rgb):
    rgb = white_balance(rgb, 1.07, 1.0, 0.92)
    rgb = exposure(rgb, 0.18)
    rgb = tone(rgb, monotone_curve([(0, 0.04), (0.2, 0.19), (0.5, 0.505), (0.8, 0.79), (1, 0.955)]))
    rgb = hue_tweak(rgb, 22, 38, sat=0.96, value=1.03)    # soft, glowing skin
    rgb = hue_tweak(rgb, 110, 60, shift=-10, sat=0.72)    # pastel, slightly yellow greens
    rgb = hue_tweak(rgb, 205, 50, shift=-6, sat=0.82)     # blues lean cyan, gentle
    rgb = hue_tweak(rgb, 350, 30, sat=0.88)               # tame magenta-reds
    rgb = saturation(rgb, 0.92)
    return split_tone(rgb, shadows=(0.47, 0.5, 0.53), highlights=(0.56, 0.52, 0.46),
                      shadow_amount=0.05, highlight_amount=0.07)


def _superia400(rgb):
    rgb = white_balance(rgb, 0.98, 1.02, 1.02)
    rgb = tone(rgb, monotone_curve([(0, 0.02), (0.2, 0.15), (0.5, 0.51), (0.8, 0.85), (1, 0.98)]))
    rgb = hue_tweak(rgb, 120, 55, shift=8, sat=1.22)      # vivid, cool greens
    rgb = hue_tweak(rgb, 215, 45, shift=6, sat=1.12, value=0.95)  # deep blues
    rgb = hue_tweak(rgb, 0, 30, shift=-6, sat=1.05)       # reds lean magenta
    rgb = saturation(rgb, 1.08)
    return split_tone(rgb, shadows=(0.40, 0.56, 0.52), highlights=(0.52, 0.49, 0.53),
                      shadow_amount=0.16, highlight_amount=0.05)


def _polaroid(rgb):
    rgb = white_balance(rgb, 1.06, 1.03, 0.9)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.25, 0.27), (0.5, 0.52), (0.75, 0.76), (1, 0.97)]))
    rgb = hue_tweak(rgb, 210, 60, shift=-12, sat=0.75)    # blues drift to cyan
    rgb = hue_tweak(rgb, 0, 35, sat=0.85)
    rgb = saturation(rgb, 0.72)
    rgb = split_tone(rgb, shadows=(0.36, 0.56, 0.56), highlights=(0.62, 0.57, 0.42),
                     shadow_amount=0.22, highlight_amount=0.16, balance=0.45)
    return fade(rgb, black=0.11, white=0.93)


def _disposable(rgb):
    rgb = white_balance(rgb, 1.06, 1.03, 0.88)  # cheap-film yellow-green cast
    rgb = exposure(rgb, 0.1)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.12, 0.06), (0.5, 0.54), (0.85, 0.92), (1, 0.99)]))
    rgb = hue_tweak(rgb, 5, 35, sat=1.25)                 # hot reds
    rgb = hue_tweak(rgb, 120, 60, shift=-10, sat=0.9)
    rgb = saturation(rgb, 1.12)
    rgb = split_tone(rgb, shadows=(0.47, 0.55, 0.45), shadow_amount=0.10)
    return fade(rgb, black=0.03, white=1.0)


def _y2k(rgb):
    rgb = white_balance(rgb, 0.92, 1.0, 1.12)   # cool auto-white-balance of early CCDs
    rgb = exposure(rgb, 0.05)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.15, 0.11), (0.5, 0.53), (0.8, 0.88), (0.93, 0.975), (1, 1.0)]))
    rgb = hue_tweak(rgb, 200, 50, sat=1.3)                # electric cyan/blue
    rgb = hue_tweak(rgb, 300, 45, sat=1.2)                # magentas
    rgb = hue_tweak(rgb, 25, 30, shift=-6, sat=1.05)      # skin leans pink
    return saturation(rgb, 1.22)


def _cinestill(rgb):
    rgb = white_balance(rgb, 0.93, 0.99, 1.10)  # tungsten-balanced stock: cool
    rgb = tone(rgb, monotone_curve([(0, 0.03), (0.2, 0.17), (0.5, 0.51), (0.8, 0.85), (1, 0.975)]))
    rgb = hue_tweak(rgb, 180, 60, sat=1.12)               # teal
    rgb = hue_tweak(rgb, 15, 35, sat=1.1, value=1.03)     # glowing reds/neon
    rgb = saturation(rgb, 1.04)
    return split_tone(rgb, shadows=(0.36, 0.53, 0.60), highlights=(0.62, 0.52, 0.42),
                      shadow_amount=0.18, highlight_amount=0.10, balance=0.48)


def _bw(rgb):
    y = mono(rgb, weights=(0.36, 0.53, 0.11))  # panchromatic, slight red sensitivity (Tri-X-like)
    y = tone(y, monotone_curve([(0, 0.02), (0.12, 0.06), (0.5, 0.52), (0.88, 0.94), (1, 0.985)]))
    return y


def _instax(rgb):
    rgb = exposure(rgb, 0.25)
    rgb = white_balance(rgb, 1.02, 1.0, 1.02)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.3, 0.34), (0.6, 0.66), (1, 0.98)]))
    rgb = hue_tweak(rgb, 120, 60, shift=10, sat=0.7)      # minty greens
    rgb = hue_tweak(rgb, 340, 45, sat=0.9, value=1.04)    # soft pinks
    rgb = saturation(rgb, 0.68)
    rgb = split_tone(rgb, shadows=(0.42, 0.55, 0.60), highlights=(0.58, 0.49, 0.52),
                     shadow_amount=0.18, highlight_amount=0.10)
    return fade(rgb, black=0.07, white=0.985)


def _faded90s(rgb):
    rgb = white_balance(rgb, 1.05, 1.02, 0.9)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.25, 0.24), (0.5, 0.5), (0.75, 0.74), (1, 0.96)]))
    rgb = hue_tweak(rgb, 115, 55, shift=-10, sat=0.75)
    rgb = hue_tweak(rgb, 210, 50, sat=0.7)
    rgb = saturation(rgb, 0.8)
    rgb = split_tone(rgb, shadows=(0.46, 0.53, 0.44), highlights=(0.58, 0.54, 0.44),
                     shadow_amount=0.14, highlight_amount=0.10)
    return fade(rgb, black=0.09, white=0.95)


def _dreamy(rgb):
    rgb = exposure(rgb, 0.2)
    rgb = white_balance(rgb, 1.05, 0.99, 0.98)
    rgb = tone(rgb, monotone_curve([(0, 0.0), (0.3, 0.32), (0.7, 0.73), (1, 0.98)]))
    rgb = hue_tweak(rgb, 340, 50, sat=1.05)
    rgb = saturation(rgb, 0.9)
    rgb = split_tone(rgb, shadows=(0.5, 0.47, 0.55), highlights=(0.58, 0.5, 0.52),
                     shadow_amount=0.10, highlight_amount=0.10)
    return fade(rgb, black=0.05, white=1.0)


LOOKS: list[Look] = [
    Look("gold200", "Kodak Gold 200", _gold200,
         Effects(grain=0.013, grain_size=1.3, chroma_grain=0.25, vignette=0.14),
         "Warm golden daylight, olive greens, rich skin"),
    Look("portra400", "Kodak Portra 400", _portra400,
         Effects(grain=0.011, grain_size=1.1, chroma_grain=0.25, vignette=0.06, glow=0.05, glow_threshold=0.75),
         "Soft contrast, flattering skin, pastel greens"),
    Look("superia400", "Fuji Superia 400", _superia400,
         Effects(grain=0.015, grain_size=1.4, chroma_grain=0.2, vignette=0.10),
         "Cool green-cyan shadows, vivid greens and blues"),
    Look("polaroid", "Polaroid Vintage", _polaroid,
         Effects(grain=0.012, grain_size=1.2, chroma_grain=0.2, vignette=0.38, glow=0.10, glow_threshold=0.6,
                 glow_radius=0.02),
         "Milky blacks, cyan shadows, creamy highlights"),
    Look("disposable", "90s Disposable Camera", _disposable,
         Effects(grain=0.024, grain_size=1.8, chroma_grain=0.15, vignette=0.32, glow=0.06, glow_threshold=0.7,
                 glow_radius=0.01),
         "Flash-lit, yellow-green cast, punchy reds, heavy grain"),
    Look("y2k", "Y2K Digicam", _y2k,
         Effects(grain=0.008, grain_size=1.0, chroma_grain=1.2, sharpen=0.7),
         "Cool CCD colour, clipped highlights, crisp and saturated"),
    Look("cinestill800t", "CineStill 800T", _cinestill,
         Effects(grain=0.016, grain_size=1.4, chroma_grain=0.25, vignette=0.12, halation=0.85,
                 halation_threshold=0.72),
         "Tungsten teal, red halation around highlights"),
    Look("bw", "Black & White Film", _bw,
         Effects(grain=0.021, grain_size=1.5, vignette=0.16),
         "Panchromatic black and white, deep blacks, film grain"),
    Look("instax", "Instax Pastel", _instax,
         Effects(grain=0.008, grain_size=1.0, chroma_grain=0.2, vignette=0.10, glow=0.12, glow_threshold=0.62),
         "Bright, airy pastels, cyan shadows, pink highlights"),
    Look("faded90s", "Faded 90s Film", _faded90s,
         Effects(grain=0.015, grain_size=1.5, chroma_grain=0.2, vignette=0.14),
         "Matte blacks, muted warm colour, nostalgic"),
    Look("dreamy", "Dreamy Soft Focus", _dreamy,
         Effects(grain=0.004, grain_size=1.0, vignette=0.10, glow=0.55, glow_threshold=0.42, glow_radius=0.035,
                 glow_tint=(-0.05, 0.12)),
         "Glowing highlights, soft pastel haze"),
]
LOOKS_BY_KEY = {look.key: look for look in LOOKS}


class _GradeCube:
    """Adapter so Nv12Lut bakes a look's grade function exactly (it only calls apply_rgb)."""

    def __init__(self, look: Look):
        self.title = look.name
        self._fn = look.grade

    def apply_rgb(self, rgb: np.ndarray) -> np.ndarray:
        flat = np.asarray(rgb, np.float32).reshape(-1, 3)
        out = np.empty_like(flat)
        step = 1 << 18
        for i in range(0, len(flat), step):  # bounded memory for the HSV maths
            out[i:i + step] = self._fn(flat[i:i + step])
        return out.reshape(np.shape(rgb))


# -- optical effects on NV12 -------------------------------------------------------------------


def _box_blur(img: np.ndarray, r: int, passes: int = 3) -> np.ndarray:
    """Separable box blur (3 passes ~ gaussian) on a small float image, edges clamped."""
    if r < 1:
        return img
    out = np.asarray(img, np.float32)
    k = np.float32(1.0 / (2 * r + 1))
    for _ in range(passes):
        n = out.shape[0]  # rows
        c = np.cumsum(np.pad(out, ((r + 1, r), (0, 0)), mode="edge"), axis=0, dtype=np.float32)
        out = (c[2 * r + 1:2 * r + 1 + n] - c[:n]) * k
        n = out.shape[1]  # columns
        c = np.cumsum(np.pad(out, ((0, 0), (r + 1, r)), mode="edge"), axis=1, dtype=np.float32)
        out = (c[:, 2 * r + 1:2 * r + 1 + n] - c[:, :n]) * k
    return out


_scalers = threading.local()


def _resize_gray(img: np.ndarray, w: int, h: int) -> np.ndarray:
    """Bilinear resize of a uint8 image with swscale. One scaler per (size pair, thread) is kept:
    frame.reformat would build a new one each call, which costs ~3 ms for an upscale."""
    cache = getattr(_scalers, "cache", None)
    if cache is None:
        cache = _scalers.cache = {}
    key = (img.shape[1], img.shape[0], w, h)
    scaler = cache.get(key)
    if scaler is None:
        scaler = cache[key] = VideoReformatter()
    frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(img), format="gray")
    return scaler.reformat(frame, width=w, height=h, interpolation="BILINEAR").to_ndarray()


@dataclass
class FrameFx:
    """One frame's optical-effect inputs (LookProcessor.frame_params)."""
    glow_y: np.ndarray | None  # (h/8, w/8) uint8 screen-blend amount, or None
    push_u: np.ndarray | None  # (h/8, w/8) uint8, 128 = no chroma push
    push_v: np.ndarray | None
    sharpen_k: int  # unsharp amount x256 (0 = off)
    clarity_k: int  # mid-tone local contrast x256 (negative softens; 0 = off)
    aberration: float  # radial colour-plane shift (0 = off)
    vignette: float  # 0 = off
    noise: np.ndarray | None  # (h+64, w+64) int16 grain in code values
    chroma_noise: np.ndarray | None  # (h/2+64, w/2+64) int16
    offsets: tuple[int, int, int, int]  # grain (x, y) and chroma grain (x, y) offsets, 0..63
    grain_weight: np.ndarray  # (256,) int16, x256, by luma


class LookProcessor:
    """Applies one look at a given strength to NV12 frames (one frame at a time per processor:
    the pipeline's worker thread). Full-frame maps (glow, sharpen blur) are computed once per
    frame; the per-pixel work then runs in horizontal stripes on the LUT thread pool, in integer
    maths. Caches per frame size."""

    def __init__(self, look: Look, strength: float = 1.0, seed: int | None = None, colour: bool = True):
        """`colour=False`: only the optical effects; the look's colour is then baked into the
        output's single colour table (colour.py) instead of a table pass of its own."""
        if not 0.0 <= strength <= 1.0:
            raise ValueError(f"strength must be 0..1, got {strength}")
        self.look = look
        self.strength = strength
        self._tables: NV12Tables | None = _baked(look).tables(strength) if colour else None
        e, s = look.effects, strength
        self._grain = e.grain * s
        self._chroma_grain = e.grain * e.chroma_grain * s
        self._vignette = e.vignette * s
        self._glow = e.glow * s
        self._halation = e.halation * s
        self._sharpen = e.sharpen * s
        self._clarity = e.clarity * s
        self._aberration = e.chromatic_aberration * s
        self._leaks = e.light_leaks * s
        self._frame = 0  # drives the light leak's drift (a frame counter, so runs are repeatable)
        self._rng = np.random.default_rng(seed)
        self._lock = threading.Lock()
        # grain by luma, x256: strongest in the mid-tones, weakest in deep shadow and highlight
        y = np.arange(256, dtype=np.float32) / 255
        self._grain_weight = np.round((np.clip(4 * y * (1 - y), 0, 1) ** 0.7 * 0.85 + 0.15) * 256).astype(np.int16)

    @property
    def name(self) -> str:
        return self.look.name

    @property
    def has_effects(self) -> bool:
        return bool(self._glow or self._halation or self._sharpen or self._vignette or self._grain
                    or self._clarity or self._aberration or self._leaks)

    def warm(self, w: int, h: int) -> None:
        """Build this processor's grain and vignette textures for frames of w x h now (they are
        shared caches), so its first frame on the video thread does not stall."""
        if w % 2 or h % 2 or not self.has_effects:
            return
        self.frame_params(np.full((h, w), 128, np.uint8), w, h)
        self._frame -= 1
        if self._vignette:
            self._vignette_gain(w, h)
        if self._aberration:
            _aberration_maps(w // 2, h // 2, self._aberration)

    def apply(self, frame: np.ndarray, w: int, h: int, owned: bool = False) -> np.ndarray:
        """`owned`: the caller gives `frame` away, so the optical effects may draw on it in place
        (saves a frame copy when there is no colour table of its own)."""
        if self._tables is not None:
            out = self._tables.apply(frame, w, h)
        else:
            out = frame if owned else np.array(frame, copy=True)
        if not self.has_effects:
            return out
        with self._lock:
            self._effects(out, w, h)
        return out

    @property
    def needs_luma(self) -> bool:
        """frame_params reads the frame's Y (for the glow / halation maps)."""
        return bool(self._glow or self._halation)

    def frame_params(self, y: np.ndarray | None, w: int, h: int) -> FrameFx:
        """Everything the per-pixel step needs for this frame: the small (1/8 size) glow maps,
        the grain textures and this frame's random grain offsets. Used by the CPU path below and
        by the GPU path (gpu.py), so both draw exactly the same effect."""
        glow = self._glow_small(y, w, h) if (self._glow or self._halation or self._leaks) else (None, None, None)
        self._frame += 1
        noise = self._noise(w, h) if self._grain else None
        chroma_k = int(self._chroma_grain / self._grain * 256) if (noise is not None and self._chroma_grain) else 0
        ox, oy, cx, cy = (int(v) for v in self._rng.integers(0, 64, 4))
        return FrameFx(glow_y=glow[0], push_u=glow[1], push_v=glow[2], sharpen_k=int(self._sharpen * 256),
                       clarity_k=int(round(self._clarity * 256)), aberration=self._aberration,
                       vignette=self._vignette, noise=noise,
                       chroma_noise=self._chroma_noise(w, h, chroma_k) if chroma_k else None,
                       offsets=(ox, oy, cx, cy), grain_weight=self._grain_weight)

    def _effects(self, out: np.ndarray, w: int, h: int) -> None:
        y = out[:h]
        uv = out[h:h + h // 2].reshape(h // 2, w // 2, 2)
        fx = self.frame_params(y, w, h)
        glow_y = push_u = push_v = None
        if fx.glow_y is not None:
            glow_y = _resize_gray(fx.glow_y, w, h)
            push_u, push_v = (None if m is None else _resize_gray(m, w // 2, h // 2).astype(np.int16) - 128
                              for m in (fx.push_u, fx.push_v))
        blur = None
        if fx.sharpen_k:
            blur = _resize_gray(_resize_gray(y, max(2, w // 2), max(2, h // 2)), w, h).astype(np.int32)
        wide = None
        if fx.clarity_k:
            wide = _resize_gray(_resize_gray(y, max(2, w // 8), max(2, h // 8)), w, h).astype(np.int32)
        gain = self._vignette_gain(w, h) if fx.vignette else None
        if fx.aberration:  # shift the colour planes radially (whole plane first: stripes read across rows)
            (uy, ux), (vy, vx) = _aberration_maps(w // 2, h // 2, fx.aberration)
            src = uv.copy()
            uv[:, :, 0] = src[uy, ux, 0]
            uv[:, :, 1] = src[vy, vx, 1]
        noise = fx.noise
        ox, oy, cx, cy = fx.offsets
        sharpen_k = fx.sharpen_k
        rows = h // 2  # stripes on chroma rows so luma and chroma stay aligned
        threads = min(_MAX_THREADS, os.cpu_count() or 1) if w * h >= 640 * 360 else 1
        bounds = [rows * i // threads for i in range(threads + 1)]

        cnoise = fx.chroma_noise

        clarity_k = fx.clarity_k

        # 16-bit, in-place arithmetic where every product fits (255*255, 127*256); sharpen, clarity
        # and a brightening vignette (gain > 256) can exceed 16 bits, so those use 32 bits.
        def stripe(r0: int, r1: int) -> None:
            a, b = 2 * r0, 2 * r1
            acc = y[a:b].astype(np.int16)
            tmp = np.empty_like(acc)
            if glow_y is not None:  # screen blend: acc += glow * (255 - acc) / 256, never clips
                np.subtract(255, acc, out=tmp)
                t16 = tmp.view(np.uint16)
                np.multiply(t16, glow_y[a:b], out=t16)
                np.right_shift(t16, 8, out=t16)
                acc += tmp
            if wide is not None:  # clarity: wide unsharp mask, weighted toward the mid-tones
                d = acc.astype(np.int32) - wide[a:b]
                d *= clarity_k
                d *= _MID_WEIGHT[acc]
                d >>= 16
                acc += d.astype(np.int16)
                np.clip(acc, 0, 255, out=acc)
            if blur is not None:
                d = acc.astype(np.int32) - blur[a:b]
                d *= sharpen_k
                d >>= 8
                np.clip(d, -255, 255, out=d)
                acc += d.astype(np.int16)
                np.clip(acc, 0, 255, out=acc)
            if gain is not None:
                g32 = acc.astype(np.int32)
                g32 *= gain[a:b]
                g32 >>= 8
                np.clip(g32, 0, 255, out=g32)
                acc[...] = g32
            if noise is not None:
                np.take(self._grain_weight, acc, out=tmp)  # weight by brightness
                np.multiply(tmp, noise[oy + a:oy + b, ox:ox + w], out=tmp)
                np.add(tmp, 128, out=tmp)  # round to nearest: a floor would darken by half a level
                np.right_shift(tmp, 8, out=tmp)
                acc += tmp
            np.clip(acc, 0, 255, out=acc)
            y[a:b] = acc
            for k, push, dx, dy in ((0, push_u, cx, cy), (1, push_v, (cx + 31) % 64, (cy + 17) % 64)):
                if push is None and cnoise is None:
                    continue
                c = uv[r0:r1, :, k].astype(np.int16)
                if push is not None:
                    c += push[r0:r1]
                if cnoise is not None:
                    c += cnoise[dy + r0:dy + r1, dx:dx + w // 2]
                np.clip(c, 0, 255, out=c)
                uv[r0:r1, :, k] = c

        if threads == 1:
            stripe(0, rows)
            return
        futures = [_executor().submit(stripe, a, b) for a, b in zip(bounds, bounds[1:])]
        for f in futures:
            f.result()

    def _glow_small(self, y: np.ndarray, w: int, h: int):
        """Glow/bloom and halation at 1/8 size: the luma add map (uint8, for a screen blend) and
        the chroma push maps (uint8, 128 = no push, or None). Scaled up to full size by the caller."""
        e = self.look.effects
        sw, sh = max(8, w // 8), max(8, h // 8)
        small = _resize_gray(y, sw, sh).astype(np.float32) / 255 if (self._glow or self._halation) else None
        add_y = np.zeros((sh, sw), np.float32)
        push_u = np.zeros((sh, sw), np.float32)
        push_v = np.zeros((sh, sw), np.float32)
        if self._glow:
            src = np.clip((small - e.glow_threshold) / (1 - e.glow_threshold), 0, 1) ** 1.3
            g = _box_blur(src, max(1, round(e.glow_radius * sh)))
            add_y += g * self._glow
            push_u += g * self._glow * e.glow_tint[0]
            push_v += g * self._glow * e.glow_tint[1]
        if self._halation:
            src = np.clip((small - e.halation_threshold) / (1 - e.halation_threshold), 0, 1) ** 2
            near = _box_blur(src, max(1, round(0.006 * sh)))
            wide = _box_blur(src, max(1, round(0.018 * sh)))
            ring = np.clip(wide * 1.6 - src * 0.6, 0, 1) + near * 0.4  # spreads past the edge
            hal = ring * self._halation
            add_y += hal * 0.35
            push_v += hal * 0.55   # red
            push_u -= hal * 0.18   # toward orange rather than magenta
        if self._leaks:  # a warm light leak drifting slowly along the top edge (~30 s cycle at 30 fps)
            t = self._frame / 900.0
            yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
            cx = (0.15 + 0.7 * (0.5 + 0.5 * np.sin(2 * np.pi * t))) * sw
            cy = (-0.05 + 0.15 * np.sin(2 * np.pi * t * 0.7)) * sh
            r = 0.45 * max(sw, sh)
            leak = np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)) * self._leaks
            add_y += leak * 0.45
            push_v += leak * 0.55  # red-orange
            push_u -= leak * 0.35
        glow_y = np.clip(add_y * 255, 0, 255).astype(np.uint8)
        maps = [np.clip(push * 127 + 128, 0, 255).astype(np.uint8) if np.any(push) else None
                for push in (push_u, push_v)]
        return glow_y, maps[0], maps[1]

    def _chroma_noise(self, w: int, h: int, k: int) -> np.ndarray:
        r = self._grain_radius(h)
        key = ("c", w, h, r, round(self._grain, 5), k)
        with _tex_lock:
            tex = _tex_cache.get(key)
        if tex is None:
            # dye clouds are softer than silver grain: blur, renormalise, then scale
            base = _soft_noise(w, h, r)
            n = base * float(self._grain * 255)
            tex = np.clip(np.round(n * k / 256), -127, 127).astype(np.int16)
            _cache_put(key, tex)
        return tex

    def _vignette_gain(self, w: int, h: int) -> np.ndarray:
        key = ("v", w, h, round(self._vignette, 5))
        with _tex_lock:
            gain = _tex_cache.get(key)
        if gain is None:
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            m = max(w, h)
            nx = ((xx + 0.5) / w * 2 - 1) * (w / m)
            ny = ((yy + 0.5) / h * 2 - 1) * (h / m)
            r = np.sqrt(nx * nx + ny * ny) / np.sqrt((w / m) ** 2 + (h / m) ** 2)  # 1 at the corners
            t = np.clip((r - 0.32) / (1.0 - 0.32), 0, 1)
            fall = t * t * (3 - 2 * t)  # smoothstep
            gain = np.round((1 - self._vignette * fall) * 256).astype(np.int32)  # > 256 = brighter corners
            _cache_put(key, gain)
        return gain

    def _grain_radius(self, h: int) -> int:
        return max(0, round(self.look.effects.grain_size * h / 1080 - 0.75))

    def _noise(self, w: int, h: int) -> np.ndarray:
        """Grain texture (h+64, w+64) int16, already scaled to the look's amplitude in code
        values (std = grain * 255); a random 0..63 offset per frame makes it move."""
        r = self._grain_radius(h)
        key = ("n", w, h, r, round(self._grain, 5))
        with _tex_lock:
            tex = _tex_cache.get(key)
        if tex is None:
            n = _base_noise(w, h, r)
            tex = np.clip(np.round(n * (self._grain * 255)), -127, 127).astype(np.int16)
            _cache_put(key, tex)
        return tex


_tex_cache: dict[tuple, np.ndarray] = {}  # grain / vignette textures shared by all processors
_tex_lock = threading.Lock()
_TEX_CACHE_MAX = 12


def _cache_put(key: tuple, arr: np.ndarray) -> None:
    with _tex_lock:
        if len(_tex_cache) >= _TEX_CACHE_MAX:
            _tex_cache.pop(next(iter(_tex_cache)))  # oldest first
        _tex_cache[key] = arr


_soft_bases: dict[tuple[int, int, int], np.ndarray] = {}


def _soft_noise(w: int, h: int, r: int) -> np.ndarray:
    """The chroma grain's softer, unit-variance base field (shared like _base_noise)."""
    key = (w, h, r)
    with _noise_lock:
        n = _soft_bases.get(key)
    if n is None:
        n = _box_blur(_base_noise(w, h, r).astype(np.float32), 1, passes=2)
        n = n / (n.std() + 1e-6)
        with _noise_lock:
            if len(_soft_bases) > 4:
                _soft_bases.clear()
            _soft_bases[key] = n
    return n


_ab_cache: dict[tuple, tuple] = {}
_ab_lock = threading.Lock()


def _aberration_maps(cw: int, ch: int, amount: float):
    """Source (row, col) index maps for the U and V planes (cw x ch): V (red) is magnified and U
    (blue) shrunk around the centre by `amount`, nearest sample (the GPU does the same)."""
    key = (cw, ch, round(amount, 6))
    with _ab_lock:
        maps = _ab_cache.get(key)
    if maps is None:
        yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
        out = []
        for scale in (1 + amount, 1 - amount):  # U, V
            sx = (xx + 0.5 - cw / 2) * scale + cw / 2 - 0.5
            sy = (yy + 0.5 - ch / 2) * scale + ch / 2 - 0.5
            out.append((np.clip(np.floor(sy + 0.5), 0, ch - 1).astype(np.intp),
                        np.clip(np.floor(sx + 0.5), 0, cw - 1).astype(np.intp)))
        maps = tuple(out)
        with _ab_lock:
            if len(_ab_cache) > 4:
                _ab_cache.clear()
            _ab_cache[key] = maps
    return maps


# clarity works on the mid-tones: weight x256 by luma (0 at black and white, 256 at mid grey)
_MID_WEIGHT = np.round(np.clip(4 * (np.arange(256) / 255) * (1 - np.arange(256) / 255), 0, 1) * 256).astype(np.int32)


_noise_bases: dict[tuple[int, int, int], np.ndarray] = {}
_noise_lock = threading.Lock()


def _base_noise(w: int, h: int, blur_r: int) -> np.ndarray:
    """Unit-variance grain field (h+64, w+64) float32 with blob radius `blur_r`, shared by all
    looks and strengths so switching does not regenerate it (that takes ~0.2 s at 1080p)."""
    key = (w, h, blur_r)
    with _noise_lock:
        n = _noise_bases.get(key)
        if n is None:
            n = np.random.default_rng(0x5EED + blur_r).standard_normal((h + 64, w + 64)).astype(np.float32)
            if blur_r:
                n = _box_blur(n, blur_r, passes=2)
            n /= n.std() + 1e-6
            if len(_noise_bases) > 6:
                _noise_bases.clear()
            _noise_bases[key] = n
        return n


_bake_cache: dict[str, Nv12Lut] = {}
_bake_lock = threading.Lock()


def _baked(look: Look) -> Nv12Lut:
    with _bake_lock:
        nv = _bake_cache.get(look.key)
        if nv is None:
            nv = Nv12Lut(_GradeCube(look), look.name)
            _bake_cache[look.key] = nv
        return nv
