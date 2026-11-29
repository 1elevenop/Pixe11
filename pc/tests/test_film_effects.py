import numpy as np
import pytest

from phonecam import looks
from phonecam.effects import Adjustments, film_effects, film_processor, zoom_crop
from phonecam.pipeline import nv12_zoom, unzoom

W, H = 128, 64


def grey(v=128):
    return np.full((H * 3 // 2, W), v, np.uint8)


def test_nothing_set_means_no_processor():
    assert film_effects(None, 0, Adjustments()) is None
    assert film_processor(None, 0, Adjustments(exposure=1.0)) is None  # colour sliders are not film effects


def test_sliders_work_without_a_look_and_add_to_a_look():
    fx = film_effects(None, 0, Adjustments(fx_grain=50, fx_vignette=-40, fx_glow=30))
    assert fx.grain > 0 and fx.vignette > 0 and fx.glow > 0
    look = looks.LOOKS_BY_KEY["portra400"]
    both = film_effects(look, 0.5, Adjustments(fx_grain=50))
    assert both.grain == pytest.approx(look.effects.grain * 0.5 + fx.grain)
    assert film_effects(look, 0.0, Adjustments(fx_vignette=-50)).glow == 0  # look at 0 %: only the slider
    assert film_effects(None, 0, Adjustments(fx_vignette=40)).vignette < 0  # positive = lighter corners


def test_grain_size_zero_is_automatic():
    from phonecam.effects import SLIDERS_BY_KEY

    assert SLIDERS_BY_KEY["fx_grain_size"].fmt(0) == "Auto" and SLIDERS_BY_KEY["fx_grain_size"].fmt(25) == "25"
    look = looks.LOOKS_BY_KEY["disposable"]
    assert film_effects(look, 1.0, Adjustments()).grain_size == look.effects.grain_size
    assert film_effects(None, 0, Adjustments(fx_grain=30)).grain_size == pytest.approx(1.2)
    assert film_effects(None, 0, Adjustments(fx_grain=30, fx_grain_size=25)).grain_size == pytest.approx(1.25)


def test_strong_sharpen_on_a_hard_edge_does_not_wrap_around():
    frame = grey(16)
    frame[:H, W // 2:] = 235
    proc = film_processor(looks.LOOKS_BY_KEY["y2k"], 1.0, Adjustments(fx_sharpen=100), seed=1)
    proc._grain = proc._chroma_grain = 0  # sharpening only
    out = proc.apply(frame, W, H)[:H].astype(int)
    assert out[:, : W // 2 - 6].max() <= 16 and out[:, W // 2 + 6:].min() >= 235  # no bright/dark speckles


def test_brighter_corners_clip_instead_of_wrapping():
    proc = film_processor(None, 0, Adjustments(fx_vignette=100), seed=1)
    out = proc.apply(grey(230), W, H)[:H].astype(int)
    assert out[0, 0] >= 230 and out[H // 2, W // 2] == 230 and out.max() <= 255


def test_clarity_adds_midtone_contrast_and_negative_softens():
    frame = grey(110)
    frame[:H, W // 2:] = 150
    edge = lambda o: int(o[H // 2, W // 2]) - int(o[H // 2, W // 2 - 1])  # noqa: E731
    up = film_processor(None, 0, Adjustments(fx_clarity=100), seed=1).apply(frame, W, H)
    down = film_processor(None, 0, Adjustments(fx_clarity=-100), seed=1).apply(frame, W, H)
    assert edge(up) > 40 > edge(down)


def test_chromatic_aberration_moves_colour_at_the_edges_not_the_centre():
    w, h = 1280, 720
    frame = np.full((h * 3 // 2, w), 128, np.uint8)
    uv = frame[h:].reshape(h // 2, w // 2, 2)
    uv[:, ::8] = (90, 170)  # thin vertical colour stripes
    out = film_processor(None, 0, Adjustments(fx_chromatic_aberration=100), seed=1).apply(frame, w, h)
    ouv = out[h:].reshape(h // 2, w // 2, 2)
    mid = slice(w // 4 - 4, w // 4 + 4)
    assert np.array_equal(ouv[h // 4, mid], uv[h // 4, mid])  # the centre stays put
    edge_u, edge_v = ouv[h // 4, :16, 0], ouv[h // 4, :16, 1]
    assert not np.array_equal(np.flatnonzero(edge_u == 90), np.flatnonzero(edge_v == 170))  # planes split


def test_light_leaks_are_warm_at_the_top_and_repeatable():
    a = film_processor(None, 0, Adjustments(fx_light_leaks=100), seed=3)
    b = film_processor(None, 0, Adjustments(fx_light_leaks=100), seed=3)
    out_a, out_b = a.apply(grey(100), W, H), b.apply(grey(100), W, H)
    assert np.array_equal(out_a, out_b)
    v = out_a[H:].reshape(H // 2, W // 2, 2)[..., 1].astype(int)
    assert v[:4].mean() > v[-4:].mean() + 3  # redder at the top edge


def test_zoom_crop_and_tap_mapping():
    assert zoom_crop(Adjustments(), 1920, 1080) is None
    crop = zoom_crop(Adjustments(fx_zoom=50), 1920, 1080)  # 2x, centred
    assert crop == (480, 270, 960, 540)
    assert unzoom(0.5, 0.5, crop, 1920, 1080) == (0.5, 0.5)
    assert unzoom(0.0, 0.0, crop, 1920, 1080) == (0.25, 0.25)
    left = zoom_crop(Adjustments(fx_zoom=100, fx_pan_x=-100, fx_pan_y=100), 1920, 1080)
    assert left[0] == 0 and left[1] + left[3] == 1080 and all(v % 2 == 0 for v in left)
    frame = np.zeros((H * 3 // 2, W), np.uint8)
    frame[:H, : W // 2] = 200  # left half bright
    out = nv12_zoom(frame, W, H, (0, 0, W // 2, H // 2))
    assert out.shape == frame.shape and out[:H].mean() > 190  # the bright corner now fills the frame
