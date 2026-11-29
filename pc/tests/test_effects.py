import numpy as np
import pytest

from phonecam import effects
from phonecam.effects import SLIDERS, Adjustments, bake, grade, tone_points
from phonecam.looks import luma
from phonecam.lut import nv12_to_rgb, rgb_to_nv12

RAMP = np.stack(np.meshgrid(np.linspace(0, 1, 17), np.linspace(0, 1, 17), np.linspace(0, 1, 17),
                            indexing="ij"), -1).reshape(-1, 3).astype(np.float32)
GREY = np.repeat(np.linspace(0, 1, 33, dtype=np.float32)[:, None], 3, 1)


def test_identity_is_no_stage():
    assert Adjustments().is_identity and bake(Adjustments()) is None
    assert not Adjustments(tint=1).is_identity


def test_with_value_clamps_to_the_slider_range():
    a = Adjustments().with_value("exposure", 9).with_value("contrast", -500)
    assert a.exposure == 3.0 and a.contrast == -100
    with pytest.raises(KeyError):
        Adjustments().with_value("nope", 1)


def test_every_slider_has_a_field_and_units_match_the_recipes():
    names = {f for f in Adjustments.__dataclass_fields__}
    assert [s.key for s in SLIDERS] == list(Adjustments.__dataclass_fields__)
    assert names == set(effects.SLIDERS_BY_KEY)
    assert SLIDERS[0].fmt(0.2) == "+0.20" and SLIDERS[1].fmt(-15) == "-15" and SLIDERS[1].fmt(0) == "0"


@pytest.mark.parametrize("key,value,check", [
    ("exposure", 1.0, lambda a, b: luma(b)[16] > luma(a)[16] + 0.1),
    ("exposure", -1.0, lambda a, b: luma(b)[16] < luma(a)[16] - 0.1),
    ("contrast", 60, lambda a, b: luma(b)[8] < luma(a)[8] and luma(b)[24] > luma(a)[24]),
    ("contrast", -60, lambda a, b: luma(b)[8] > luma(a)[8] and luma(b)[24] < luma(a)[24]),
    ("shadows", 60, lambda a, b: luma(b)[8] > luma(a)[8] + 0.03),
    ("highlights", -60, lambda a, b: luma(b)[24] < luma(a)[24] - 0.03),
    ("blacks", 60, lambda a, b: luma(b)[0] > 0.02),
    ("whites", -60, lambda a, b: luma(b)[32] < 0.98),
])
def test_tone_sliders_move_grey_the_right_way(key, value, check):
    out = grade(Adjustments().with_value(key, value))(GREY)
    assert check(GREY, out)
    assert np.all(np.diff(luma(out)) >= -1e-4)  # never inverts tones


def test_tone_curve_is_monotone_at_the_extremes():
    for v in (-100, 100):
        a = Adjustments(contrast=v, highlights=-v, shadows=v, whites=-v, blacks=v)
        ys = [y for _, y in tone_points(a)]
        assert ys == sorted(ys) and 0 <= ys[0] and ys[-1] <= 1


def test_colour_sliders():
    warm = grade(Adjustments(temperature=60))(RAMP)
    assert (warm[:, 0] - RAMP[:, 0]).mean() > 0.02 and (warm[:, 2] - RAMP[:, 2]).mean() < -0.02
    magenta = grade(Adjustments(tint=60))(RAMP)
    assert (magenta[:, 1] - RAMP[:, 1]).mean() < -0.01
    mono = grade(Adjustments(saturation=-100))(RAMP)
    assert np.allclose(mono[:, 0], mono[:, 1], atol=1e-5) and np.allclose(mono[:, 1], mono[:, 2], atol=1e-5)
    # vibrance lifts dull colours more than vivid ones
    dull, vivid = np.array([[0.5, 0.45, 0.4]], np.float32), np.array([[0.9, 0.2, 0.1]], np.float32)
    f = grade(Adjustments(vibrance=80))
    spread = lambda c: float(c.max() - c.min())  # noqa: E731
    assert spread(f(dull)) / spread(dull) > spread(f(vivid)) / spread(vivid)
    assert abs(float(luma(grade(Adjustments(temperature=60))(GREY))[16]) - 0.5) < 0.03  # grey keeps its brightness


def test_baked_tables_apply_to_nv12_frames():
    w, h = 64, 32
    rgb = np.repeat(np.linspace(0.05, 0.95, w, dtype=np.float32)[None, :, None], h, 0).repeat(3, 2)
    frame = rgb_to_nv12(rgb)
    tables = bake(Adjustments(exposure=1.0))
    out = nv12_to_rgb(tables.apply(frame, w, h), w, h)
    assert luma(out).mean() > luma(nv12_to_rgb(frame, w, h)).mean() + 0.1
    # a smooth gradient stays smooth (no banding from the 6-bit chroma table)
    assert np.abs(np.diff(out[h // 2, :, 1].astype(np.float32))).max() < 0.05


def test_stacking_on_a_look_does_not_add_visible_banding():
    from phonecam.looks import LOOKS_BY_KEY, LookProcessor

    w, h = 256, 16
    x = np.linspace(0, 1, w, dtype=np.float32)
    rgb = np.stack([x, 0.3 + 0.4 * x, 1 - x], -1)[None].repeat(h, 0)  # smooth colour sweep
    frame = rgb_to_nv12(rgb)
    look = LookProcessor(LOOKS_BY_KEY["portra400"], 1.0, seed=0)
    look._grain = look._chroma_grain = look._vignette = 0  # colour only
    one = nv12_to_rgb(look.apply(frame, w, h), w, h)[h // 2]
    two = nv12_to_rgb(bake(Adjustments(saturation=10)).apply(look.apply(frame, w, h), w, h), w, h)[h // 2]
    step = lambda img: np.abs(np.diff(img.astype(np.float32), axis=0)).max()  # noqa: E731
    assert step(two) < max(2 * step(one), 0.03)
