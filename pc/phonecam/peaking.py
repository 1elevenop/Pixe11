"""Focus peaking for the preview (no Qt): the sharpest edges tinted, so it shows what is in focus while the
Focus slider moves. Only the preview gets it (Pipeline._preview), never the camera output.

An edge is where the luma (R + 2G + B) / 4 changes fast between neighbours: |dx| + |dy| over a 2-pixel step,
at or above `THRESHOLD`. Out-of-focus parts have soft edges, so they stay as they are.
"""
from __future__ import annotations

import numpy as np

THRESHOLD = 56  # |dx| + |dy| of the luma (0..510) that counts as a sharp edge


def edges(rgb: np.ndarray, threshold: int = THRESHOLD) -> np.ndarray:
    """A bool mask (h, w) of the sharp edges of an RGB uint8 picture."""
    c = rgb.astype(np.int16)
    y = (c[..., 0] + 2 * c[..., 1] + c[..., 2]) >> 2
    mag = np.zeros(y.shape, np.int16)
    mag[:, 1:-1] = np.abs(y[:, 2:] - y[:, :-2])
    mag[1:-1, :] += np.abs(y[2:, :] - y[:-2, :])
    return mag >= threshold


def mark(rgb: np.ndarray, colour: tuple[int, int, int], threshold: int = THRESHOLD) -> np.ndarray:
    """`rgb` with its sharp edges painted `colour` (in place when it is writable; returns it)."""
    if not rgb.flags.writeable:
        rgb = rgb.copy()
    rgb[edges(rgb, threshold)] = colour
    return rgb
