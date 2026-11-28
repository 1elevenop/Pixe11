"""Mirror / flip / rotate on NV12 buffers without colour conversion or scaling."""
from __future__ import annotations

from typing import Literal

import numpy as np


def nv12_transform(
    frame: np.ndarray,
    w: int,
    h: int,
    mirror: bool,
    flip: bool,
    rotate: Literal[0, 90, 180, 270],
) -> tuple[np.ndarray, int, int]:
    """Transform an NV12 frame shaped (h*3//2, w).

    Order: mirror (left-right), flip (up-down), then rotate clockwise by
    `rotate` degrees. Returns (buffer, new_w, new_h); with every transform off
    the input is returned as is.
    """
    if w % 2 or h % 2:
        raise ValueError(f"NV12 needs even dimensions, got {w}x{h}")
    if rotate not in (0, 90, 180, 270):
        raise ValueError(f"rotate must be 0, 90, 180 or 270, got {rotate}")
    if not (mirror or flip or rotate):
        return frame, w, h

    y = frame[:h]
    uv = frame[h:].reshape(h // 2, w // 2, 2)  # U/V pairs travel together
    axes = (0, 1)
    if mirror:
        y, uv = y[:, ::-1], uv[:, ::-1]
    if flip:
        y, uv = y[::-1], uv[::-1]
    if rotate:
        k = -rotate // 90  # np.rot90 is counter-clockwise; negative k is clockwise
        y, uv = np.rot90(y, k, axes), np.rot90(uv, k, axes)

    new_h, new_w = y.shape
    out = np.empty((new_h * 3 // 2, new_w), dtype=frame.dtype)
    out[:new_h] = y
    out[new_h:] = uv.reshape(new_h // 2, new_w)
    return out, new_w, new_h
