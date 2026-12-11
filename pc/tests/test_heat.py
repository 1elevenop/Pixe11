import colorsys

import numpy as np
import pytest

from phonecam import heat, presets
from phonecam.colour import ColourBaker, ColourState
from phonecam.effects import Adjustments, _GradeFn, grade
from phonecam.lut import Nv12Lut, nv12_to_rgb, rgb_to_nv12, rgb_to_yuv, yuv_to_rgb

LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)


def _luma(rgb):
    return np.asarray(rgb, np.float32) @ LUMA


def test_palettes_start_and_end_where_they_should():
    first = {name: heat.palette_table(i)[0] for i, name in enumerate(heat.NAMES)}
    last = {name: heat.palette_table(i)[-1] for i, name in enumerate(heat.NAMES)}
    assert heat.NAMES == ["Heat", "Ironbow", "Rainbow", "White-hot", "Black-hot"]
    for name in ("Heat", "White-hot"):
        assert np.allclose(first[name], 0) and np.allclose(last[name], 1)
    assert np.allclose(first["Black-hot"], 1) and np.allclose(last["Black-hot"], 0)
    assert _luma(first["Ironbow"]) < 0.02 and _luma(last["Ironbow"]) > 0.97
    r, g, b = first["Rainbow"]
    assert b > r and b > g  # cold = blue
    r, g, b = last["Rainbow"]
    assert r > 0.8 and g < 0.1 and b < 0.1  # hot = red


def test_palettes_run_in_order():
    for name, stops in heat.PALETTES:
        pos = [p for p, _ in stops]
        assert pos[0] == 0 and pos[-1] == 1 and all(b > a for a, b in zip(pos, pos[1:])), name
    for i, name in enumerate(heat.NAMES):
        y = _luma(heat.palette_table(i))
        if name == "Rainbow":  # ordered by hue: violet/blue -> cyan -> green -> yellow -> red
            hues = [colorsys.rgb_to_hsv(*c)[0] for c in heat.palette_table(i)]
            assert all(b <= a + 1e-6 for a, b in zip(hues, hues[1:]))
        elif name == "Black-hot":
            assert np.all(np.diff(y) < 0)
        else:
            assert np.all(np.diff(y) > 0), name


def test_heat_function():
    assert heat.heat_fn(Adjustments(heat_palette=2)) is None  # off
    ramp = np.linspace(0, 1, 11, dtype=np.float32)[:, None].repeat(3, 1)
    out = heat.heat_fn(Adjustments(heat=1))(ramp)
    assert np.allclose(out[0], 0, atol=1e-6) and np.allclose(out[-1], 1, atol=1e-6)
    assert np.allclose(heat.heat_fn(Adjustments(heat=1, heat_blend=100))(ramp), ramp, atol=1e-6)
    half = heat.heat_fn(Adjustments(heat=1, heat_palette=4, heat_blend=50))(ramp)  # black-hot, half
    assert np.allclose(half, 0.5, atol=1e-6)
    assert heat.band(0, 0) == (0.0, 1.0)
    lo, hi = heat.band(50, -100)
    assert hi - lo == pytest.approx(heat.MIN_WIDTH) and (lo + hi) / 2 == pytest.approx(0.75)
    lo, hi = heat.band(0, 100)
    assert (lo, hi) == pytest.approx((-0.5, 1.5))
    narrow = heat.heat_fn(Adjustments(heat=1, heat_palette=3, heat_width=-100))(ramp)  # white-hot
    assert np.allclose(narrow[:5], 0) and np.allclose(narrow[6:], 1)  # all outside the band clips


def test_off_heat_settings_do_not_touch_the_colour_table():
    adj = Adjustments(heat_palette=2, heat_width=-40, heat_blend=30)
    assert adj.colour_part().is_identity
    assert ColourBaker().bake(ColourState(adj=adj.colour_part())) is None
    on = Adjustments(heat=1, heat_palette=2, heat_width=-40).colour_part()
    assert (on.heat, on.heat_palette, on.heat_width) == (1, 2, -40)


def _table(t):
    return np.stack([t.luma, t.chroma & 0xFF, t.chroma >> 8], -1).reshape(64, 64, 256, 3).astype(int)


def _grid():
    c = np.arange(64) * 4 + 1.5
    u, v, y = np.meshgrid(c, c, np.arange(256), indexing="ij")
    rgb = yuv_to_rgb(y, u, v)
    real = np.abs(rgb_to_yuv(rgb) - np.stack([y, u, v], -1)).max(-1) < 0.6  # in gamut, not clipped
    return real


@pytest.mark.parametrize("palette", range(len(heat.PALETTES)))
def test_bake_matches_the_exact_table_even_when_narrow(palette):
    real = _grid()
    for width, centre in ((0, 0), (-100, 30)):
        adj = Adjustments(heat=1, heat_palette=palette, heat_width=width, heat_centre=centre)
        exact = Nv12Lut(_GradeFn(heat.heat_fn(adj)), exact=True)
        ref = np.rint(exact._plain + exact._delta).clip(0, 255).astype(int)
        baked = _table(ColourBaker().bake(ColourState(adj=adj)))
        assert np.abs(baked - ref).max(-1)[real].max() <= 1
        if width == -100 and palette < 3:  # the plain 81-knot bake can't follow a narrow colour palette
            fast = Nv12Lut(_GradeFn(heat.heat_fn(adj)))
            assert np.abs(np.rint(fast._plain + fast._delta) - ref).max(-1)[real].max() > 5


def test_bake_after_other_colour_sliders_stays_close():
    real = _grid()
    adj = Adjustments(exposure=0.3, contrast=20, saturation=-30, heat=1, heat_palette=0, heat_width=-50)
    before, fn = grade(Adjustments(exposure=0.3, contrast=20, saturation=-30)), heat.heat_fn(adj)
    exact = Nv12Lut(_GradeFn(lambda x: fn(before(x))), exact=True)
    ref = np.rint(exact._plain + exact._delta).clip(0, 255).astype(int)
    d = np.abs(_table(ColourBaker().bake(ColourState(adj=adj))) - ref).max(-1)[real]
    assert np.percentile(d, 99.9) <= 2 and d.mean() < 0.1


def test_frame_matches_the_exact_per_pixel_heat():
    # a slow vertical gradient (one luma code per ~2 rows) with some colour across: no 2x2 block
    # spans a palette step, so chroma subsampling doesn't come into it
    w, h = 128, 440
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x = np.linspace(-0.08, 0.08, w, dtype=np.float32)
    rgb = np.clip(np.stack(np.broadcast_arrays(y + x, y, y - x), -1), 0, 1).astype(np.float32)
    frame = rgb_to_nv12(rgb)
    for palette in range(len(heat.PALETTES)):
        adj = Adjustments(heat=1, heat_palette=palette, heat_width=-20, heat_blend=25)
        ref = rgb_to_nv12(heat.heat_fn(adj)(nv12_to_rgb(frame, w, h))).astype(int)
        out = ColourBaker().bake(ColourState(adj=adj)).apply(frame, w, h).astype(int)
        err = np.abs(out - ref)
        assert err.max() <= 3 and err.mean() < 0.5, heat.NAMES[palette]


def test_heat_round_trips_through_presets():
    adj = Adjustments(exposure=0.2, heat=1, heat_palette=1, heat_centre=-20, heat_width=-35, heat_blend=15)
    p = presets.from_json(presets.to_json(presets.from_adjustments("Thermal", adj)))
    assert {k: p.values[k] for k in heat.KEYS} == {"heat": 1, "heat_palette": 1, "heat_centre": -20,
                                                  "heat_width": -35, "heat_blend": 15}
    assert presets.apply(p, Adjustments()) == adj
    gold = next(b for b in presets.BUILTINS if b.name == "Kodak Gold 200")
    assert not presets.apply(gold, adj).heat  # a built-in recipe has no heat: switching to it turns heat off
