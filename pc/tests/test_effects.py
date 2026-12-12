import numpy as np
import pytest

from phonecam import effects
from phonecam.effects import SLIDERS, SLIDERS_BY_KEY, Adjustments, bake, grade, tone_points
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


def test_simple_view_is_a_short_plain_list_and_the_rest_is_advanced():
    from phonecam import depth, heat

    # styles: a switch (Lens: its strength) and their own settings in the Simple view, not plain slider rows
    styles = {"ASCII", "Lens", heat.SECTION, depth.SECTION}
    simple = [s for s in SLIDERS if s.level == "simple" and s.section not in styles]
    assert {s.key for s in simple} == set(effects.SIMPLE_KEYS) and len(simple) <= 9
    assert all(s.hint for s in simple)
    assert all(s.level == "advanced" for s in SLIDERS if s.key not in effects.SIMPLE and s.section not in styles)
    assert not effects.advanced_in_use(Adjustments(ascii=1, ascii_size=4, ascii_colour=2))
    assert not effects.advanced_in_use(Adjustments(heat=1, heat_width=-40, fx_lens=30, fx_lens_mode=1, depth=1))
    labels = {k: effects.SLIDERS_BY_KEY[k].label for k in ("exposure", "temperature", "saturation")}
    assert labels == {"exposure": "Brightness", "temperature": "Warmth", "saturation": "Colour"}  # keys unchanged
    assert not effects.advanced_in_use(Adjustments(exposure=1, contrast=20, fx_zoom=50, fx_pan_x=10))
    assert effects.advanced_in_use(Adjustments(fx_grain=1)) and effects.advanced_in_use(Adjustments(grade_balance=-5))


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


def _mix(**values):
    a = Adjustments()
    for k, v in values.items():
        a = a.with_value(k, v)
    return effects.colour_mix(a)


def _hue(rgb):
    opp = rgb @ effects._TO_OPP.T
    return np.degrees(np.arctan2(opp[..., 2], opp[..., 1])) % 360


def test_colour_mix_is_off_until_a_band_moves():
    assert effects.colour_mix(Adjustments(saturation=50)) is None
    assert len([s for s in SLIDERS if s.section == "Colour mix"]) == 24


def test_colour_mix_leaves_greys_alone_at_every_extreme():
    for v in (-100, 100):
        f = _mix(**{s.key: v for s in SLIDERS if s.section == "Colour mix"})
        assert np.abs(f(GREY) - GREY).max() < 1 / 255


def test_red_saturation_greys_red_but_not_blue():
    f = _mix(mix_red_sat=-100)
    red, blue = np.array([[0.8, 0.1, 0.1]], np.float32), np.array([[0.1, 0.2, 0.8]], np.float32)
    out = f(red)
    assert out.max() - out.min() < 0.02
    assert np.abs(f(blue) - blue).max() < 1e-4


def test_equal_hue_shift_on_every_band_is_one_global_rotation():
    f = _mix(**{f"mix_{b}_hue": 50 for b, _, _ in effects.MIX_BANDS})
    rad = np.radians(np.arange(0, 360, 5, dtype=np.float32))  # in-gamut colours (no clipping)
    vivid = np.clip(np.stack([np.full_like(rad, 0.5), 0.2 * np.cos(rad), 0.2 * np.sin(rad)], -1)
                    @ effects._FROM_OPP.T, 0, 1).astype(np.float32)
    out = f(vivid)
    shift = (_hue(out) - _hue(vivid) + 180) % 360 - 180
    assert np.allclose(shift, 50 * effects.MIX_HUE_DEG / 100, atol=1.0)


def test_band_weights_have_no_seams():
    # one band moved: the effect fades smoothly across the hue circle, peaking at the band centre
    f = _mix(mix_green_sat=-100)
    deg = np.arange(0, 360, 2, dtype=np.float32)
    rad = np.radians(deg)
    opp = np.stack([np.full_like(rad, 0.5), 0.25 * np.cos(rad), 0.25 * np.sin(rad)], -1)
    rgb = np.clip(opp @ effects._FROM_OPP.T, 0, 1).astype(np.float32)
    loss = np.hypot(*(rgb @ effects._TO_OPP.T)[:, 1:].T) - np.hypot(*(f(rgb) @ effects._TO_OPP.T)[:, 1:].T)
    assert deg[np.argmax(loss)] == 120 and np.abs(np.diff(loss)).max() < 0.02
    assert loss[deg == 240] < 1e-3 and loss[deg == 0] < 1e-3


def _grade(**values):
    a = Adjustments()
    for k, v in values.items():
        a = a.with_value(k, v)
    return a


def _opp(rgb):
    return rgb @ effects._TO_OPP.T


def test_grading_is_off_until_a_region_has_saturation_or_luminance():
    assert effects.colour_grade(_grade(grade_shadows_hue=240, grade_balance=50)) is None
    assert effects.colour_grade(_grade(grade_shadows_sat=10)) is not None
    assert SLIDERS_BY_KEY["grade_shadows_hue"].fmt(240) == "240°"
    assert SLIDERS_BY_KEY["grade_shadows_sat"].fmt(50) == "50" and SLIDERS_BY_KEY["mix_red_hue"].fmt(20) == "+20"
    assert _grade(grade_shadows_sat=-40).grade_shadows_sat == 0  # grading saturation is 0..100


def test_region_weights_add_up_and_balance_moves_the_crossover():
    y = np.linspace(0, 1, 101, dtype=np.float32)
    for blend in (-1, 0, 1):
        for bal in (-1, 0, 1):
            ws, wm, wh = effects.grade_weights(y, blend, bal)
            assert np.allclose(ws + wm + wh, 1) and (wm >= -1e-6).all()
    assert effects.grade_weights(y, 0, 1)[2][50] > effects.grade_weights(y, 0, 0)[2][50]


def test_shadow_tint_is_blue_on_dark_grey_and_spares_light_grey():
    f = grade(_grade(grade_shadows_hue=240, grade_shadows_sat=80))
    dark, light = np.array([[0.15] * 3], np.float32), np.array([[0.85] * 3], np.float32)
    d = f(dark)[0]
    assert d[2] > d[0] + 0.03  # bluish
    hue = np.degrees(np.arctan2(_opp(f(dark))[0, 2], _opp(f(dark))[0, 1])) % 360
    assert abs(hue - 240) < 5
    assert np.abs(f(light) - light).max() < np.abs(f(dark) - dark).max() / 4
    assert np.allclose(f(np.zeros((1, 3), np.float32)), 0, atol=1e-6)  # black stays black


def test_toned_black_and_white_survives_saturation_minus_100():
    f = grade(_grade(saturation=-100, grade_highlights_hue=40, grade_highlights_sat=60))
    out = f(np.array([[0.95, 0.7, 0.6]], np.float32))[0]  # bright enough to count as a highlight
    assert out[0] > out[2] + 0.03  # warm-toned, not plain grey


def test_grading_luminance_never_reverses_tones():
    for blend in (-100, 0, 100):
        for v in (-100, 100):
            a = _grade(grade_blending=blend, grade_shadows_lum=v, grade_midtones_lum=-v, grade_highlights_lum=v,
                       grade_global_lum=v)
            ramp = np.repeat(np.linspace(0, 1, 513, dtype=np.float32)[:, None], 3, 1)
            assert np.all(np.diff(luma(grade(a)(ramp))) >= -1e-4)
