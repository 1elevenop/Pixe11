"""Fisheye lens effect: a radial remap of the output frame (ROADMAP §7 D).

Where it sits: transform -> Zoom & Pan -> **lens** -> colour table -> effects -> aspect bars. The lens
bends the upright, framed picture (so it stays centred whatever the rotation, and Pan moves the scene
under a fixed lens), and runs before the optical effects so grain, vignette and glow are never warped.
It is a pure remap, so on the GPU it shares the first pass with the transform and the colour table.

The curve (output radius -> source radius, both relative to the lens radius R):
- barrel (Strength > 0):     tan(r * a) / tan(a)
- pincushion (Strength < 0): atan(r * tan(a)) / a, the exact inverse of the barrel at the same |Strength|
with a = |Strength| / 100 * THETA_MAX. Both are monotonic at every strength (they never fold over).

Modes:
- Fill: R = half the diagonal of the visible picture (inside the aspect bars), zoomed in just enough
  that no black shows (barrel already maps corner to corner; pincushion is limited by the edge middles).
- Circle: R = half the visible picture's short side; black (Y 16, UV 128) outside, ~1 px soft edge.

One `LensMap` per (strength, mode, frame size, visible size) holds the remap quantised to 1/16 px
(X = x * 16, Y = y * 16, alpha 0..256), for luma and for chroma (U and V move together). The CPU
blends the four neighbours with 16-bit integers (weights (16 - fx) * (16 - fy) ..., sum 256), striped
over threads; the GPU (gpu.py) reads the same numbers from a texture and does the same integer
maths, so both paths give the same bytes. `source_point` maps one point the
same way (tap-to-focus).
"""
from __future__ import annotations

import math
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

THETA_MAX = 1.2  # radians at Strength 100: the centre is magnified tan(1.2)/1.2 = 2.1x
FILL, CIRCLE = 0, 1
MODES = [("Fill", FILL), ("Circle", CIRCLE)]
BLACK_Y, BLACK_UV = 16, 128
SUB = 16  # sub-pixel steps of the remap (gpu.py's lens pass uses the same)


def _curve(r: np.ndarray, strength: float) -> np.ndarray:
    """Output radius -> source radius (both relative to the lens radius), elementwise."""
    a = min(abs(strength), 100.0) / 100.0 * THETA_MAX
    if a < 1e-6:
        return r
    if strength > 0:
        return np.tan(r * a) / math.tan(a)
    return np.arctan(r * math.tan(a)) / a


def _geometry(strength: float, mode: int, vw: float, vh: float) -> tuple[float, float]:
    """(lens radius R in pixels, scale c applied to the output radius before the curve)."""
    if mode == CIRCLE:
        return min(vw, vh) / 2.0, 1.0
    big_r = math.hypot(vw, vh) / 2.0
    # Fill: the largest c <= 1 with every border point of the visible picture sampling inside it.
    # Along a ray the source radius is R * curve(c * r / R) and must stay <= the border radius r_b.
    t = np.linspace(0.0, 1.0, 257)
    bx = np.concatenate([t * vw, np.full_like(t, vw), t * vw, np.zeros_like(t)]) - vw / 2
    by = np.concatenate([np.zeros_like(t), t * vh, np.full_like(t, vh), t * vh]) - vh / 2
    rb = np.hypot(bx, by) / big_r
    rb = rb[rb > 1e-6]
    c = float(np.min(_curve(rb, -strength) / rb))  # the inverse curve gives the allowed output radius
    return big_r, min(1.0, c * (1.0 - 1e-6))


def _scale(r: np.ndarray, strength: float, c: float) -> np.ndarray:
    """Source radius / output radius (the factor applied to the offset from the centre)."""
    a = min(abs(strength), 100.0) / 100.0 * THETA_MAX
    d0 = c * (a / math.tan(a) if strength > 0 else math.tan(a) / a)  # the limit at r = 0
    safe = np.where(r > 1e-9, r, 1.0)
    return np.where(r > 1e-9, _curve(c * safe, strength) / safe, d0)


def visible_size(w: int, h: int, aspect: float | None) -> tuple[int, int]:
    """The picture inside the aspect bars (pipeline.letterbox_bars), centred in the w x h frame."""
    from .pipeline import letterbox_bars

    bars = letterbox_bars(w, h, aspect)
    if bars is None:
        return w, h
    return (w, bars[2]) if bars[0] == "rows" else (bars[2], h)


def is_on(strength: float) -> bool:
    return abs(float(strength)) >= 0.5  # the slider's step is 1: anything else is "off"


def source_point(x: float, y: float, strength: float, mode: int, w: int, h: int,
                 vw: int | None = None, vh: int | None = None) -> tuple[float, float] | None:
    """A point of the lensed output (0..1) as a point of the frame before the lens (0..1); None when
    it falls outside the circle (Circle mode). The same curve as the pixel map."""
    if not is_on(strength):
        return x, y
    vw, vh = vw or w, vh or h
    big_r, c = _geometry(strength, mode, vw, vh)
    dx, dy = x * w - w / 2, y * h - h / 2
    r = math.hypot(dx, dy) / big_r
    if mode == CIRCLE and r > 1.0:
        return None
    s = float(_scale(np.array([r]), strength, c)[0])
    return (w / 2 + dx * s) / w, (h / 2 + dy * s) / h


class LensMap:
    """The quantised remap for one frame size (build with `lens_map`, which caches)."""

    def __init__(self, strength: float, mode: int, w: int, h: int, vw: int, vh: int):
        if w % 2 or h % 2 or w < 4 or h < 4:
            raise ValueError(f"the lens needs an even frame of at least 4x4, got {w}x{h}")
        self.strength, self.mode, self.w, self.h, self.vw, self.vh = float(strength), int(mode), w, h, vw, vh
        self.key = (self.strength, self.mode, w, h, vw, vh)
        big_r, c = _geometry(self.strength, self.mode, vw, vh)
        self.luma = self._plane(w, h, 1, big_r, c)  # (X, Y, alpha) int32 arrays, shape (h, w)
        self.chroma = self._plane(w // 2, h // 2, 2, big_r, c)  # (w/2, h/2), chroma index coordinates
        self._cpu = None
        self._lock = threading.Lock()

    def _plane(self, pw: int, ph: int, step: int, big_r: float, c: float):
        """The map of a plane whose samples are `step` luma pixels apart. Sample i's centre sits at
        luma position (i + 0.5) * step; its source is quantised in this plane's index space (1/16 px)."""
        cx, cy = self.w / 2, self.h / 2
        xs = (np.arange(pw, dtype=np.float64) + 0.5) * step - cx
        ys = (np.arange(ph, dtype=np.float64) + 0.5) * step - cy
        dx, dy = np.meshgrid(xs, ys)
        r = np.hypot(dx, dy) / big_r
        s = _scale(r, self.strength, c)
        sx = (cx + dx * s) / step - 0.5  # source position in this plane's index space
        sy = (cy + dy * s) / step - 0.5
        qx = np.clip(np.rint(sx * SUB), 0, (pw - 1) * SUB).astype(np.int32)
        qy = np.clip(np.rint(sy * SUB), 0, (ph - 1) * SUB).astype(np.int32)
        if self.mode == CIRCLE:  # ~1 px soft rim in this plane's pixels
            alpha = np.clip(np.rint(((1.0 - r) * big_r / step + 0.5) * 256), 0, 256).astype(np.int32)
        else:
            alpha = np.full(r.shape, 256, np.int32)
        return qx, qy, alpha

    # -- GPU -------------------------------------------------------------------------------

    def texture(self, plane: str) -> np.ndarray:
        """(h, w, 3) float32 of X, Y, alpha (exact integers) for gpu.py."""
        qx, qy, alpha = self.luma if plane == "luma" else self.chroma
        return np.ascontiguousarray(np.stack([qx, qy, alpha], -1).astype(np.float32))

    # -- CPU -------------------------------------------------------------------------------

    @staticmethod
    def _gather(qx: np.ndarray, qy: np.ndarray, alpha: np.ndarray, pw: int, ph: int):
        """Flat top-left index and the four uint16 weights (sum 256), the same split as gpu.py:
        x0 = min(X / 16, pw - 2), fx = X - x0 * 16 (0..16, so the right neighbour always exists)."""
        x0 = np.minimum(qx // SUB, pw - 2)
        y0 = np.minimum(qy // SUB, ph - 2)
        fx, fy = qx - x0 * SUB, qy - y0 * SUB
        idx = (y0 * pw + x0).astype(np.int32).ravel()
        wts = [((SUB - fx) * (SUB - fy)), (fx * (SUB - fy)), ((SUB - fx) * fy), (fx * fy)]
        a = alpha.ravel()
        outside = np.flatnonzero(a == 0)
        rim = np.flatnonzero((a > 0) & (a < 256))
        return idx, [w.astype(np.uint16).ravel() for w in wts], outside, rim, a[rim].astype(np.int32)

    def cpu_arrays(self):
        """The CPU's gather indices and weights (built once, on first use)."""
        with self._lock:
            if self._cpu is None:
                self._cpu = (self._gather(*self.luma, self.w, self.h),
                             self._gather(*self.chroma, self.w // 2, self.h // 2))
            return self._cpu

    def apply(self, frame: np.ndarray, threads: int | None = None) -> np.ndarray:
        """The lens on an NV12 buffer (h*3//2, w); returns a new buffer, `frame` is not modified."""
        w, h = self.w, self.h
        if frame.shape != (h * 3 // 2, w) or frame.dtype != np.uint8:
            raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
        frame = np.ascontiguousarray(frame)
        (li, lw, lout, lrim, la), (ci, cw, cout, crim, ca) = self.cpu_arrays()
        out = np.empty_like(frame)
        y_src, y_dst = frame[:h].ravel(), out[:h].ravel()
        uv_src = frame[h:].reshape(h // 2, w // 2, 2)
        u_src, v_src = np.ascontiguousarray(uv_src[..., 0]).ravel(), np.ascontiguousarray(uv_src[..., 1]).ravel()
        u_dst = np.empty(w * h // 4, np.uint8)
        v_dst = np.empty(w * h // 4, np.uint8)
        jobs = [(y_src, y_dst, w, li, lw), (u_src, u_dst, w // 2, ci, cw), (v_src, v_dst, w // 2, ci, cw)]
        if threads is None:
            threads = _THREADS if w * h >= 640 * 360 else 1
        if threads <= 1:
            for job in jobs:
                _blend(*job, 0, job[3].size)
        else:
            # ~64k-pixel stripes: each fits the cache, and numpy releases the GIL inside them
            stripes = [(job, a, b) for job in jobs for a, b in _stripes(job[3].size, max(1, job[3].size // 65536))]
            for f in [_executor().submit(_blend, *job, a, b) for job, a, b in stripes]:
                f.result()
        _edge(y_dst, lout, lrim, la, BLACK_Y)
        _edge(u_dst, cout, crim, ca, BLACK_UV)
        _edge(v_dst, cout, crim, ca, BLACK_UV)
        uv_out = out[h:].reshape(h // 2, w // 2, 2)
        uv_out[..., 0] = u_dst.reshape(h // 2, w // 2)
        uv_out[..., 1] = v_dst.reshape(h // 2, w // 2)
        return out


_THREADS = max(1, min(8, os.cpu_count() or 1))
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_THREADS, thread_name_prefix="phonecam-lens")
        return _pool


def _stripes(n: int, k: int) -> list[tuple[int, int]]:
    bounds = [n * i // k for i in range(k + 1)]
    return [(a, b) for a, b in zip(bounds, bounds[1:]) if b > a]


def _blend(src: np.ndarray, dst: np.ndarray, pw: int, idx: np.ndarray, wts: list, a: int, b: int) -> None:
    """dst[a:b] = (sum of the four neighbours * their weights + 128) >> 8 in uint16 (as gpu.py's lens
    pass); every partial sum stays below 65536 because the weights add up to 256."""
    i = idx[a:b]
    acc = np.multiply(src[i], wts[0][a:b], dtype=np.uint16)
    tmp = np.empty_like(acc)
    for k, off in ((1, 1), (2, pw), (3, pw + 1)):
        np.multiply(src[off:][i], wts[k][a:b], out=tmp, dtype=np.uint16)  # src[off:]: the index without an add
        acc += tmp
    acc += 128
    acc >>= 8
    dst[a:b] = acc


def _edge(dst: np.ndarray, outside: np.ndarray, rim: np.ndarray, alpha: np.ndarray, black: int) -> None:
    """Circle mode: black outside, the rim blended toward black: (v * a + black * (256 - a) + 128) >> 8."""
    if outside.size:
        dst[outside] = black
    if rim.size:
        dst[rim] = (dst[rim].astype(np.int32) * alpha + black * (256 - alpha) + 128) >> 8


_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_MAX = 4


def cached(strength: float, mode: int, w: int, h: int, vw: int, vh: int) -> LensMap | None:
    """The map if it has been built already, else None (never builds)."""
    with _cache_lock:
        return _cache.get((float(strength), int(mode), w, h, vw, vh))


def lens_map(strength: float, mode: int, w: int, h: int, vw: int | None = None,
             vh: int | None = None) -> LensMap | None:
    """The (cached) map for these settings; None when the lens is off (Strength 0)."""
    if not is_on(strength) or w % 2 or h % 2 or w < 4 or h < 4:
        return None
    vw, vh = vw or w, vh or h
    key = (float(strength), int(mode), w, h, vw, vh)
    with _cache_lock:
        m = _cache.get(key)
        if m is not None:
            _cache.move_to_end(key)
            return m
    m = LensMap(strength, mode, w, h, vw, vh)
    with _cache_lock:
        _cache[key] = m
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return m
