"""3D colour LUTs (.cube) applied to NV12 frames.

Parsing: Adobe/Resolve `.cube` 3D LUTs (`LUT_3D_SIZE` 2-65, optional `TITLE`, `DOMAIN_MIN`/`DOMAIN_MAX`
or Resolve's `LUT_3D_INPUT_RANGE`, `#` comments, blank lines). 1D LUTs are rejected.

Applying: the per-frame work must hold 30 fps at 1080p (and ideally 2160p) in numpy, so nothing is
converted to RGB per frame. Instead the whole chain

    NV12 (BT.709 limited range) -> RGB -> LUT (trilinear) -> blend by strength -> NV12

is baked once per LUT into a table indexed by (U, V, Y) with Y at full 8-bit resolution and U/V
quantized to 6 bits (64 levels, sampled at each bin's centre, so the source chroma is off by at most
1.5 code values). A frame then costs two table gathers:

- each luma sample: Y' = T[U, V, Y] with the U/V of its 2x2 chroma block;
- each chroma sample: U'V' = T[U, V, Ycs] where Ycs is the mean of the two luma samples the chroma
  sample is sited between (H.264/HEVC default chroma location: left column, between the rows).
  Real per-pixel processing would average the four output chroma values instead; with a smooth LUT
  the difference is a fraction of a code value except on sharp luma edges inside a 2x2 block.

Changing the strength only re-blends the two baked float tables (LUT and plain round trip), it
does not re-run the trilinear interpolation. Large frames are processed in horizontal stripes on a
few worker threads (numpy releases the GIL in the gathers).
"""
from __future__ import annotations

import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

MIN_SIZE, MAX_SIZE = 2, 65
MAX_FILE_BYTES = 64 * 1024 * 1024
CHROMA_BITS = 6  # U/V levels in the baked table: 2**CHROMA_BITS each
_CB = CHROMA_BITS
_CSHIFT = 8 - _CB

# BT.709
_KR, _KB = 0.2126, 0.0722
_KG = 1.0 - _KR - _KB

_KEYWORD = re.compile(r"[A-Z][A-Z0-9_]*$")


class CubeError(ValueError):
    """A .cube file that cannot be used; the message says why."""


@dataclass(frozen=True)
class CubeLut:
    size: int
    table: np.ndarray  # (size, size, size, 3) float32 indexed [b, g, r]
    domain_min: np.ndarray  # (3,) float64
    domain_max: np.ndarray
    title: str = ""

    def apply_rgb(self, rgb: np.ndarray) -> np.ndarray:
        """Trilinear lookup of RGB values (..., 3) through the LUT; returns float32 (..., 3)."""
        rgb = np.asarray(rgb, dtype=np.float32)
        n = self.size
        scale = ((n - 1) / (self.domain_max - self.domain_min)).astype(np.float32)
        x = (rgb - self.domain_min.astype(np.float32)) * scale
        np.clip(x, 0, n - 1, out=x)
        i0 = np.minimum(x.astype(np.int32), n - 2)
        f = x - i0
        flat = self.table.reshape(-1, 3)
        base = i0[..., 2] * (n * n) + i0[..., 1] * n + i0[..., 0]  # b, g, r strides
        fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
        out = np.zeros(rgb.shape, np.float32)
        for db, wb in ((0, 1 - fb), (1, fb)):
            for dg, wg in ((0, 1 - fg), (1, fg)):
                wbg = wb * wg
                row = base + (db * n * n + dg * n)
                out += flat[row] * (wbg * (1 - fr))
                out += flat[row + 1] * (wbg * fr)
        return out


def parse_cube(text: str) -> CubeLut:
    size: int | None = None
    title = ""
    dmin = np.zeros(3)
    dmax = np.ones(3)
    rows: list[tuple[float, float, float]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, rest = line.partition(" ")
        rest = rest.strip()
        if _KEYWORD.match(key):
            if rows:
                raise CubeError(f"line {lineno}: keyword {key} after the LUT data")
            if key == "LUT_1D_SIZE":
                raise CubeError("this is a 1D LUT; only 3D LUTs (LUT_3D_SIZE) are supported")
            if key == "LUT_3D_SIZE":
                if size is not None:
                    raise CubeError(f"line {lineno}: LUT_3D_SIZE given twice")
                try:
                    size = int(rest)
                except ValueError:
                    raise CubeError(f"line {lineno}: LUT_3D_SIZE must be a whole number, got {rest!r}") from None
                if not MIN_SIZE <= size <= MAX_SIZE:
                    raise CubeError(f"LUT_3D_SIZE must be {MIN_SIZE}-{MAX_SIZE}, got {size}")
            elif key == "TITLE":
                title = rest.strip('"')
            elif key in ("DOMAIN_MIN", "DOMAIN_MAX"):
                vals = _numbers(rest, 3, lineno, key)
                if key == "DOMAIN_MIN":
                    dmin = np.array(vals)
                else:
                    dmax = np.array(vals)
            elif key == "LUT_3D_INPUT_RANGE":  # Resolve: one min and one max for all channels
                lo, hi = _numbers(rest, 2, lineno, key)
                dmin, dmax = np.full(3, lo), np.full(3, hi)
            # other keywords (vendor extensions, LUT_1D_INPUT_RANGE, ...) do not affect a 3D LUT
            continue
        rows.append(_numbers(line, 3, lineno, "a LUT entry"))
    if size is None:
        raise CubeError("not a 3D LUT: no LUT_3D_SIZE line")
    expected = size ** 3
    if len(rows) != expected:
        raise CubeError(f"LUT_3D_SIZE {size} needs {expected} data lines, found {len(rows)}")
    if not np.all(dmax > dmin):
        raise CubeError("DOMAIN_MAX must be greater than DOMAIN_MIN for every channel")
    table = np.array(rows, dtype=np.float32).reshape(size, size, size, 3)
    return CubeLut(size=size, table=table, domain_min=dmin, domain_max=dmax, title=title)


def _numbers(text: str, count: int, lineno: int, what: str) -> tuple[float, ...]:
    parts = text.split()
    try:
        vals = tuple(float(p) for p in parts)
    except ValueError:
        vals = ()
    if len(parts) != count or len(vals) != count or not all(math.isfinite(v) for v in vals):
        raise CubeError(f"line {lineno}: expected {count} numbers for {what}, got {text!r}")
    return vals


def load_cube(path: str | os.PathLike) -> CubeLut:
    p = Path(path)
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            raise CubeError(f"{p.name} is too large for a .cube LUT")
        data = p.read_bytes()
    except OSError as e:
        raise CubeError(f"cannot read {p.name}: {e.strerror or e}") from None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")  # titles from older tools; the numbers are ASCII anyway
    return parse_cube(text)


# -- BT.709 limited range ---------------------------------------------------------


def yuv_to_rgb(y: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """8-bit-scale BT.709 limited-range Y'CbCr -> R'G'B' in [0, 1] (clipped), float32 (..., 3)."""
    yn = (np.asarray(y, np.float32) - 16) / 219
    pb = (np.asarray(u, np.float32) - 128) / 224
    pr = (np.asarray(v, np.float32) - 128) / 224
    r = yn + 2 * (1 - _KR) * pr
    b = yn + 2 * (1 - _KB) * pb
    g = (yn - _KR * r - _KB * b) / _KG
    rgb = np.stack(np.broadcast_arrays(r, g, b), axis=-1)
    return np.clip(rgb, 0, 1, out=rgb)


def rgb_to_yuv(rgb: np.ndarray) -> np.ndarray:
    """R'G'B' in [0, 1] (..., 3) -> 8-bit-scale BT.709 limited-range Y'CbCr floats (..., 3), unrounded."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    yn = _KR * r + _KG * g + _KB * b
    out = np.empty(rgb.shape, np.float32)
    out[..., 0] = 16 + 219 * yn
    out[..., 1] = 128 + 224 * (b - yn) / (2 * (1 - _KB))
    out[..., 2] = 128 + 224 * (r - yn) / (2 * (1 - _KR))
    return out


def nv12_to_rgb(frame: np.ndarray, w: int, h: int) -> np.ndarray:
    """Reference (slow) NV12 -> RGB float (h, w, 3), chroma upsampled by repetition."""
    y = frame[:h]
    uv = frame[h:h * 3 // 2].reshape(h // 2, w // 2, 2)
    up = uv.repeat(2, axis=0).repeat(2, axis=1)
    return yuv_to_rgb(y, up[..., 0], up[..., 1])


def rgb_to_nv12(rgb: np.ndarray) -> np.ndarray:
    """Reference (slow) RGB float (h, w, 3) -> NV12 uint8, chroma averaged over each 2x2 block."""
    h, w = rgb.shape[:2]
    yuv = rgb_to_yuv(rgb)
    out = np.empty((h * 3 // 2, w), np.uint8)
    out[:h] = _to_u8(yuv[..., 0])
    c = yuv[..., 1:].reshape(h // 2, 2, w // 2, 2, 2).mean(axis=(1, 3))
    out[h:] = _to_u8(c).reshape(h // 2, w)
    return out


def _to_u8(x: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(x), 0, 255).astype(np.uint8)


# -- baked NV12 tables ------------------------------------------------------------


def _chroma_map() -> np.ndarray:
    """uint16 NV12 chroma pair (U low byte, V high byte) -> table row offset, stored twice in one
    uint64 so that viewing the gathered result as int32 gives the offset for both luma columns."""
    pair = np.arange(65536, dtype=np.uint64)
    u, v = pair & 0xFF, pair >> 8
    off = (((u >> _CSHIFT) << _CB) | (v >> _CSHIFT)) << 8
    return (off | (off << 32)).astype("<u8")


_CHROMA_MAP = _chroma_map()


# luma levels the colour function is evaluated at (see Nv12Lut): 81 levels over the video range,
# closer together in the shadows where film curves bend fastest, with knots exactly at its edges
# 16 and 235. Measured against the exact table: every built-in look within 2 code values.
Y_KNOTS = np.unique(np.concatenate([np.linspace(0, 16, 3), 16 + 219 * np.linspace(0, 1, 77) ** 1.6,
                                    np.linspace(235, 255, 3)])).astype(np.float32)


_knots_lock = threading.Lock()
_knots: np.ndarray | None = None


def knot_rgb() -> np.ndarray:
    """The RGB colours a colour function is evaluated at for a fast bake: every table chroma
    centre x Y_KNOTS, shape (levels, levels, knots, 3). Shared and read-only."""
    global _knots
    with _knots_lock:
        if _knots is None:
            levels = 1 << _CB
            step = 256 / levels
            centres = np.arange(levels, dtype=np.float32) * step + (step - 1) / 2
            ku, kv, ky = np.meshgrid(centres, centres, Y_KNOTS, indexing="ij")
            _knots = yuv_to_rgb(ky, ku, kv)
            _knots.flags.writeable = False
        return _knots


_plain: np.ndarray | None = None


def _plain_table() -> np.ndarray:
    """The plain NV12 -> RGB -> NV12 round trip of every table entry (it never changes). Shared, read-only."""
    global _plain
    with _knots_lock:
        if _plain is None:
            levels = 1 << _CB
            step = 256 / levels
            centres = np.arange(levels, dtype=np.float32) * step + (step - 1) / 2
            u, v, y = np.meshgrid(centres, centres, np.arange(256, dtype=np.float32), indexing="ij")
            _plain = rgb_to_yuv(yuv_to_rgb(y, u, v))
            _plain.flags.writeable = False
        return _plain


def _delta_from_knots(graded: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    """YUV change made at the knots, interpolated linearly along Y to all 256 levels."""
    delta = rgb_to_yuv(graded) - rgb_to_yuv(rgb)  # (levels, levels, knots, 3)
    k = np.clip(np.searchsorted(Y_KNOTS, np.arange(256), side="right") - 1, 0, len(Y_KNOTS) - 2)
    t = ((np.arange(256) - Y_KNOTS[k]) / (Y_KNOTS[k + 1] - Y_KNOTS[k])).astype(np.float32)[:, None]
    return delta[:, :, k] * (1 - t) + delta[:, :, k + 1] * t


class Nv12Lut:
    """A .cube LUT baked for NV12 frames; `tables(strength)` gives what the pipeline applies."""

    def __init__(self, cube: CubeLut, name: str = "", exact: bool = False):
        """`exact`: evaluate the colour function at every one of the 256 luma levels. By default
        it is evaluated at Y_KNOTS (81 levels, including the limited-range edges 16 and 235 where
        the YUV -> RGB clip bends the curve) and the change it makes is interpolated linearly in
        between: ~3x fewer evaluations, within 2 code values of the exact table on real colours."""
        self.cube = cube
        self.name = name or cube.title
        levels = 1 << _CB
        step = 256 / levels
        centres = np.arange(levels, dtype=np.float32) * step + (step - 1) / 2
        u, v, y = np.meshgrid(centres, centres, np.arange(256, dtype=np.float32), indexing="ij")
        plain = rgb_to_yuv(yuv_to_rgb(y, u, v))  # (levels, levels, 256, 3)
        if exact:
            graded = rgb_to_yuv(np.clip(cube.apply_rgb(yuv_to_rgb(y, u, v)), 0, 1))
            self._delta = graded - plain
        else:
            rgb = knot_rgb()
            self._delta = _delta_from_knots(np.clip(cube.apply_rgb(rgb), 0, 1), rgb)
        self._plain = plain

    @classmethod
    def from_knots(cls, graded: np.ndarray, name: str = "") -> "Nv12Lut":
        """A table from colours already graded at `knot_rgb()` (same shape): lets a caller cache
        part of a colour chain and re-run only the part that changed."""
        self = cls.__new__(cls)
        self.cube, self.name = None, name
        self._plain = _plain_table()
        self._delta = _delta_from_knots(np.clip(graded, 0, 1), knot_rgb())
        return self

    def tables(self, strength: float) -> NV12Tables:
        """Blend the LUT result with the plain round trip: 0 = no change, 1 = full LUT."""
        if not 0.0 <= strength <= 1.0:
            raise ValueError(f"strength must be 0..1, got {strength}")
        yuv = _to_u8(self._plain + np.float32(strength) * self._delta).reshape(-1, 3)
        luma = np.ascontiguousarray(yuv[:, 0])
        chroma = (yuv[:, 1].astype("<u2") | (yuv[:, 2].astype("<u2") << 8)).astype("<u2")
        return NV12Tables(luma, chroma)


_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_STRIPE_MIN_PIXELS = 1280 * 720
_MAX_THREADS = 4


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_MAX_THREADS, thread_name_prefix="phonecam-lut")
        return _pool


@dataclass(frozen=True)
class NV12Tables:
    luma: np.ndarray  # uint8, flat index (Uq * levels + Vq) * 256 + Y
    chroma: np.ndarray  # little-endian uint16 U' | V' << 8, same index with the chroma-sited Y

    def apply(self, frame: np.ndarray, w: int, h: int, threads: int | None = None) -> np.ndarray:
        """Return a new NV12 buffer (h*3//2, w) with the LUT applied; `frame` is not modified."""
        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w) or frame.dtype != np.uint8:
            raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
        frame = np.ascontiguousarray(frame)
        out = np.empty_like(frame)
        rows = h // 2  # chroma rows; stripe i covers luma rows 2*r0..2*r1
        if threads is None:
            threads = min(_MAX_THREADS, os.cpu_count() or 1) if w * h >= _STRIPE_MIN_PIXELS else 1
        threads = max(1, min(threads, rows))
        if threads == 1:
            self._stripe(frame, out, w, h, 0, rows)
            return out
        bounds = [rows * i // threads for i in range(threads + 1)]
        futures = [_executor().submit(self._stripe, frame, out, w, h, a, b) for a, b in zip(bounds, bounds[1:])]
        for f in futures:
            f.result()
        return out

    def _stripe(self, frame: np.ndarray, out: np.ndarray, w: int, h: int, r0: int, r1: int) -> None:
        n = r1 - r0
        if n <= 0:
            return
        y2 = frame[2 * r0:2 * r1].reshape(n, 2, w)
        pairs = frame[h + r0:h + r1].view("<u2")  # (n, w/2): U | V << 8
        offsets = _CHROMA_MAP[pairs].view(np.int32)  # (n, w): each chroma offset twice
        out[2 * r0:2 * r1].reshape(n, 2, w)[...] = self.luma[y2 + offsets.reshape(n, 1, w)]
        cosited = y2[:, 0, ::2].astype(np.int32)
        cosited += y2[:, 1, ::2]
        cosited >>= 1
        cosited += offsets[:, ::2]
        out[h + r0:h + r1].view("<u2")[...] = self.chroma[cosited]
