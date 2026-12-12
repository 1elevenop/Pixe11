"""Fisheye lens (lens.py) and its place in the output chain (pipeline.py)."""
import av
import numpy as np
import pytest

from phonecam import gpu, lens
from phonecam.effects import Adjustments, SLIDERS_BY_KEY
from phonecam.pipeline import Pipeline, letterbox_bars, unzoom
from phonecam.presets import FRAME_KEYS, apply as apply_preset, from_adjustments
from phonecam.vcam import VirtualCamOutput
from test_pipeline import FakeAudio, Opener


def _frame(w=320, h=180, y=200):
    f = np.full((h * 3 // 2, w), 128, np.uint8)
    f[:h] = y
    return f


def _grid(w=320, h=180):
    f = _frame(w, h, 60)
    f[:h:12] = 235
    f[:h, ::12] = 235
    return f


def _pipeline(monkeypatch=None, **kw):
    if monkeypatch is not None:
        monkeypatch.setattr(gpu, "_surface", None)  # the CPU path (test_gpu.py compares the GPU with it)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    p.LENS_ASYNC = False
    return p


def test_strength_zero_is_off():
    assert lens.lens_map(0, lens.FILL, 320, 180) is None
    assert lens.lens_map(0.2, lens.CIRCLE, 320, 180) is None
    assert lens.source_point(0.3, 0.7, 0, lens.CIRCLE, 320, 180) == (0.3, 0.7)


def test_curves_never_fold_and_invert_each_other():
    r = np.linspace(0, 1, 1001)
    for s in (100, 50, 1, -1, -50, -100):
        f = lens._curve(r, s)
        assert np.all(np.diff(f) > 0) and f[0] == 0 and f[-1] == pytest.approx(1)
        assert np.allclose(lens._curve(f, -s), r, atol=1e-9)


@pytest.mark.parametrize("strength", [100, 40, -40, -100])
def test_fill_shows_no_black(strength):
    out = lens.lens_map(strength, lens.FILL, 320, 180).apply(_frame())
    assert out[:180].min() == 200 and (out[180:] == 128).all()


def test_barrel_magnifies_the_centre_and_pincushion_shrinks_it():
    w, h = 320, 180
    for s, bigger in ((60, True), (-60, False)):
        x, _ = lens.source_point(0.6, 0.5, s, lens.FILL, w, h)
        assert (abs(x - 0.5) < 0.1) == bigger  # a point off-centre came from nearer the centre (magnified)


def test_circle_is_black_outside_and_untouched_in_the_middle():
    w, h = 320, 180
    out = lens.lens_map(50, lens.CIRCLE, w, h).apply(_frame())
    y, uv = out[:h], out[h:]
    assert y[0, 0] == 16 and y[h // 2, 5] == 16 and y[h // 2, w - 5] == 16 and (uv[0, :4] == 128).all()
    assert y[h // 2, w // 2] == 200 and y[3, w // 2] == 200  # the circle touches the top and bottom
    assert lens.source_point(0.02, 0.02, 50, lens.CIRCLE, w, h) is None
    assert lens.source_point(0.5, 0.5, 50, lens.CIRCLE, w, h) == pytest.approx((0.5, 0.5))


def test_the_map_and_source_point_agree():
    w, h = 320, 180
    m = lens.lens_map(70, lens.FILL, w, h)
    qx, qy, _ = m.luma
    for px, py in ((10, 10), (160, 90), (300, 20), (77, 150)):
        sx, sy = lens.source_point((px + 0.5) / w, (py + 0.5) / h, 70, lens.FILL, w, h)
        assert qx[py, px] / lens.SUB == pytest.approx(sx * w - 0.5, abs=0.05)
        assert qy[py, px] / lens.SUB == pytest.approx(sy * h - 0.5, abs=0.05)


def test_threaded_apply_matches_one_thread():
    f = np.random.default_rng(3).integers(0, 256, (720 * 3 // 2, 1280), dtype=np.uint8)
    m = lens.lens_map(-80, lens.CIRCLE, 1280, 720)
    assert np.array_equal(m.apply(f, threads=1), m.apply(f, threads=4))


def test_pipeline_off_keeps_the_frame_untouched(monkeypatch):
    p = _pipeline(monkeypatch)
    f = _grid()
    p.set_lens(0, lens.CIRCLE)
    buf, w, h, changed = p._transformed(av.VideoFrame.from_ndarray(f, format="nv12"))
    assert not changed and np.array_equal(buf, f) and p.unlens(0.01, 0.01) == (0.01, 0.01)


def test_pipeline_applies_the_lens_after_zoom_and_before_the_bars(monkeypatch):
    p = _pipeline(monkeypatch)
    f = _grid()
    p.set_zoom(40, 30, 0)
    p.set_aspect(1.0)
    p.set_lens(60, lens.CIRCLE)
    buf, w, h, _ = p._transformed(av.VideoFrame.from_ndarray(f, format="nv12"))
    kind, start, size = letterbox_bars(w, h, 1.0)
    assert kind == "cols" and (buf[:h, :start] == 16).all()
    # the circle fits the visible square, not the whole frame
    assert buf[2, start + 2] == 16 and buf[h // 2, start + 3] != 16 and buf[3, w // 2] != 16
    m = p._lens_shown
    assert (m.vw, m.vh) == (size, h)


def test_lens_map_is_built_off_the_video_thread(monkeypatch):
    p = _pipeline(monkeypatch)
    p.LENS_ASYNC = True
    p.set_lens(33, lens.FILL)
    frame = av.VideoFrame.from_ndarray(_grid(322, 182), format="nv12")
    first = p._transformed(frame)[0]
    assert np.array_equal(first, _grid(322, 182))  # not ready yet: the frame goes out without it
    for _ in range(200):
        if lens.cached(33.0, lens.FILL, 322, 182, 322, 182) is not None:
            break
        import time
        time.sleep(0.01)
    assert not np.array_equal(p._transformed(frame)[0], first)


@pytest.mark.parametrize("mode,zoom,aspect,rot", [(lens.FILL, 0, None, 0), (lens.FILL, 50, 1.0, 90),
                                                  (lens.CIRCLE, 30, 21 / 9, 0), (lens.FILL, 0, None, 180)])
def test_a_click_maps_back_through_the_lens(monkeypatch, mode, zoom, aspect, rot):
    """Draw a dot, run the chain, click where it landed: the mapped point is the dot."""
    w, h = 320, 180
    up = _frame(w, h, 40) if rot % 180 == 0 else _frame(h, w, 40)
    dot = (round(up.shape[1] * 0.42), round(up.shape[0] * 2 // 3 * 0.45))  # upright frame, before zoom
    up[dot[1] - 1:dot[1] + 1, dot[0] - 1:dot[0] + 1] = 255
    from phonecam.transform import nv12_transform
    inv = {0: 0, 90: 270, 180: 180}[rot]
    uw, uh = up.shape[1], up.shape[0] * 2 // 3
    src, sw, sh = nv12_transform(up, uw, uh, False, False, inv)  # the source the phone would send
    p = _pipeline(monkeypatch)
    p.set_transform(False, False, rot)
    p.set_zoom(zoom, 20, -10)
    p.set_aspect(aspect)
    p.set_lens(-55 if mode == lens.FILL and rot == 180 else 55, mode)
    buf, ow, oh, _ = p._transformed(av.VideoFrame.from_ndarray(src, format="nv12"))
    y = buf[:oh].astype(int)
    yy, xx = np.unravel_index(np.argmax(y), y.shape)
    x, yv = (xx + 0.5) / ow, (yy + 0.5) / oh
    assert p.visible(x, yv)
    pt = p.unlens(x, yv)
    assert pt is not None
    ux, uy = unzoom(*pt, p.zoom_crop(ow, oh), ow, oh)
    assert ux * ow == pytest.approx(dot[0], abs=2.5) and uy * oh == pytest.approx(dot[1], abs=2.5)


def test_circle_corner_click_maps_to_nothing(monkeypatch):
    p = _pipeline(monkeypatch)
    p.set_lens(40, lens.CIRCLE)
    p._transformed(av.VideoFrame.from_ndarray(_grid(), format="nv12"))
    assert p.unlens(0.03, 0.05) is None and p.unlens(0.5, 0.5) == pytest.approx((0.5, 0.5))


def test_lens_sliders_are_spatial_and_saved_with_presets():
    for key in ("fx_lens", "fx_lens_mode"):
        assert SLIDERS_BY_KEY[key].spatial and key not in FRAME_KEYS
    adj = Adjustments(fx_lens=-35, fx_lens_mode=1, exposure=0.5)
    assert adj.colour_part() == Adjustments(exposure=0.5)  # never re-bakes the colour table
    p = from_adjustments("Fish", adj)
    assert p.values["fx_lens"] == -35 and p.values["fx_lens_mode"] == 1
    assert apply_preset(p, Adjustments()) == adj
