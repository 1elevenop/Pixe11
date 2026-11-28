"""Measure the per-frame cost of the 3D LUT on NV12 frames (uv run python -m tools.bench_lut)."""
from __future__ import annotations

import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from phonecam.lut import Nv12Lut, parse_cube  # noqa: E402


def warm_cube(size: int) -> str:
    """A non-trivial 33^3-style grade: warm shadows, lifted blacks, a little S-curve."""
    lines = [f"LUT_3D_SIZE {size}"]
    s = np.linspace(0, 1, size)
    for b in s:
        for g in s:
            for r in s:
                rgb = np.array([r, g, b])
                rgb = 0.04 + 0.92 * (rgb * rgb * (3 - 2 * rgb))
                rgb *= (1.05, 1.0, 0.92)
                lines.append("%.6f %.6f %.6f" % tuple(np.clip(rgb, 0, 1)))
    return "\n".join(lines)


def frame(w: int, h: int) -> np.ndarray:
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:h, 0:w]
    y = ((xx * 7 + yy * 3) % 220 + 16 + rng.integers(0, 4, (h, w))).astype(np.uint8)
    uv = ((np.mgrid[0:h // 2, 0:w][1] // 37) % 100 + 78).astype(np.uint8)
    return np.concatenate([y, uv])


def timed(fn, n=50):
    fn()
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t)
    return np.median(ts) * 1e3, np.percentile(ts, 95) * 1e3


def main() -> None:
    text = warm_cube(33)
    t = time.perf_counter()
    cube = parse_cube(text)
    print(f"parse 33^3 .cube: {(time.perf_counter() - t) * 1e3:.0f} ms")
    t = time.perf_counter()
    lut = Nv12Lut(cube)
    print(f"bake: {(time.perf_counter() - t) * 1e3:.0f} ms")
    med, _ = timed(lambda: lut.tables(0.7), n=10)
    print(f"strength change (re-blend): {med:.1f} ms")
    tables = lut.tables(1.0)
    for w, h in ((1920, 1080), (3840, 2160)):
        f = frame(w, h)
        for threads in (1, None):
            med, p95 = timed(lambda: tables.apply(f, w, h, threads=threads))
            label = "1 thread" if threads == 1 else "auto threads"
            print(f"{w}x{h} {label}: median {med:.2f} ms, p95 {p95:.2f} ms")


if __name__ == "__main__":
    main()
