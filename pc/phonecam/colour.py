"""The whole colour part of the output as ONE baked NV12 table: LUT -> look colour -> effects colour
(-> Heat, heat.py, when it is on).

Before, each stage had its own table pass per frame (and quantised chroma again each time); now
the three colour functions are composed and baked together, so a frame pays one pass (~3-4 ms at
1080p) whatever is switched on. The look's optical effects (glow, grain, ...) stay a separate
per-frame step after this table (looks.LookProcessor with colour=False).

Baking evaluates the colour functions at lut.knot_rgb(). The slow parts are cached so a change
only re-runs what it affects:
- the LUT's raw output (per loaded LUT): a LUT strength change only re-blends it;
- the look's raw output (per LUT, LUT strength and look): a look strength change only re-blends it;
- an effects slider re-runs only the effects colour on top of both.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace

import numpy as np

from . import effects, heat
from .looks import Look, _GradeCube
from .lut import CubeLut, Nv12Lut, NV12Tables, knot_rgb


@dataclass(frozen=True)
class ColourState:
    cube: CubeLut | None = field(default=None, compare=False)
    cube_id: str = ""  # identifies `cube` (e.g. its path); compared instead of the array
    lut_strength: float = 1.0
    look: Look | None = None
    look_strength: float = 1.0
    adj: effects.Adjustments = effects.Adjustments()

    @property
    def lut_on(self) -> bool:
        return self.cube is not None and self.lut_strength > 0

    @property
    def look_on(self) -> bool:
        return self.look is not None and self.look_strength > 0

    @property
    def is_identity(self) -> bool:
        return not (self.lut_on or self.look_on) and self.adj.is_identity


class ColourBaker:
    """Bakes a ColourState into NV12Tables (one bake at a time per baker)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cube_key: str | None = None
        self._cube_raw: np.ndarray | None = None
        self._look_key: tuple | None = None
        self._look_raw: np.ndarray | None = None

    def bake(self, state: ColourState) -> NV12Tables | None:
        """None when nothing changes colour (the pipeline then skips the pass entirely)."""
        if state.is_identity:
            return None
        with self._lock:
            x = self._lut_and_look(state)
        heat_fn = heat.heat_fn(state.adj)
        adj = replace(state.adj, **{k: 0.0 for k in heat.KEYS}) if heat_fn else state.adj
        if not adj.is_identity:
            x = effects.grade(adj)(x)
        if heat_fn is not None:  # last, evaluated at every luma level (see heat.py)
            return heat.bake_tables(x, knot_rgb(), heat_fn)
        return Nv12Lut.from_knots(x, "Colour").tables(1.0)

    def _lut_and_look(self, state: ColourState) -> np.ndarray:
        x = np.array(knot_rgb())
        if state.lut_on:
            if self._cube_key != state.cube_id or self._cube_raw is None:
                self._cube_raw = np.clip(state.cube.apply_rgb(x), 0, 1)
                self._cube_key = state.cube_id
            x += np.float32(state.lut_strength) * (self._cube_raw - x)
        if state.look_on:
            key = (state.cube_id if state.lut_on else None, state.lut_strength if state.lut_on else 0, state.look.key)
            if self._look_key != key or self._look_raw is None:
                self._look_raw = np.clip(_GradeCube(state.look).apply_rgb(x), 0, 1)
                self._look_key = key
            x += np.float32(state.look_strength) * (self._look_raw - x)
        return x
