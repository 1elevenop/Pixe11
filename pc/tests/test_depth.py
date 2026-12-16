"""Depth (depth.py): the effect tables, the CPU effect, the smoothing, the estimator thread with a fake model,
the download, and the pipeline hook. No test needs the real model or the network; the one that uses the real
model skips when it isn't on this PC."""
import hashlib
import io
import os
import threading
import time
from pathlib import Path

import av
import numpy as np
import pytest

from phonecam import depth, gpu
from phonecam.depth import download_model as real_download  # conftest swaps the module's for a refusing fake
from phonecam.effects import SLIDERS_BY_KEY, Adjustments, bake
from phonecam.lut import rgb_to_nv12
from phonecam.pipeline import Pipeline, letterbox_bars
from phonecam.presets import FRAME_KEYS, apply as apply_preset, from_adjustments
from phonecam.vcam import VirtualCamOutput
from test_pipeline import FakeAudio, Opener

REAL_MODEL = Path(os.environ.get("LOCALAPPDATA", "")) / "Pixe11" / "models" / depth.MODEL_FILE
ART = Path(__file__).resolve().parents[2] / "art" / "mascot" / "figure-plush.png"


class FakeBackend:
    """The model's stand-in: brightness = near."""
    provider = "CPU"
    long_side = 28
    max_fps = 1000.0

    def __init__(self):
        self.calls = []

    def run(self, rgb):
        self.calls.append(rgb.shape)
        return rgb.astype(np.float32).mean(-1) * 3 + 7  # any scale: the smoother normalises it


def _frame(w=64, h=36):
    x = np.linspace(0, 1, w, dtype=np.float32)
    rgb = np.stack([np.broadcast_to(x, (h, w))] * 3, -1)  # dark left (far) .. bright right (near)
    return rgb_to_nv12(rgb.copy())


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


# -- tables and the effect ----------------------------------------------------------------------------

def test_tables_off_view_and_fog():
    assert depth.effect_tables(Adjustments()) is None
    view = depth.effect_tables(Adjustments(depth=1))
    assert (view.alpha == 256).all()  # Blend 0: only the colours
    assert view.v[255] > 200 and view.u[0] > 128  # near = warm (red: V high), far = cool (blue: U high)
    assert (depth.effect_tables(Adjustments(depth=1, depth_blend=100)).alpha == 0).all()
    fog = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG))
    assert fog.alpha[255] == 0 and fog.alpha[0] == round(0.8 * 256)  # near is clear, the far back 80 %
    assert (np.diff(fog.alpha.astype(int)) <= 0).all()  # more fog farther away (lower codes)
    assert fog.y[0] > 220  # white
    near = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG, depth_distance=-100))
    far = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG, depth_distance=100))
    assert (near.alpha > 0).sum() > (fog.alpha > 0).sum() > (far.alpha > 0).sum() > 0
    thick = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG, depth_fog=100))
    thin = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG, depth_fog=-100))
    assert thick.alpha[0] == 256 and 0 < thin.alpha[0] < 40
    accent = depth.FOG_COLOURS.index(("Accent", None))
    green = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.FOG, depth_fog_colour=accent), (0, 1, 0))
    assert green.u[0] < 60 and green.v[0] < 60


def test_upsample_aligns_texel_centres_and_clamps():
    m = np.array([[0, 255]], np.uint8)
    assert depth.upsample(m, 4, 1).tolist() == [[0, 64, 191, 255]]
    assert depth.upsample(np.full((3, 5), 77, np.uint8), 64, 36).min() == 77
    rng = np.random.default_rng(1)
    small = rng.integers(0, 256, (9, 16), dtype=np.uint8)
    big = depth.upsample(small, 160, 90)
    # against a float reference with the same convention
    xs = np.clip((np.arange(160) + 0.5) * 16 / 160 - 0.5, 0, 15)
    ys = np.clip((np.arange(90) + 0.5) * 9 / 90 - 0.5, 0, 8)
    x0, y0 = np.floor(xs).astype(int), np.floor(ys).astype(int)
    x1, y1 = np.minimum(x0 + 1, 15), np.minimum(y0 + 1, 8)
    fx, fy = xs - x0, (ys - y0)[:, None]
    s = small.astype(float)
    ref = (s[y0][:, x0] * (1 - fx) + s[y0][:, x1] * fx) * (1 - fy) + (s[y1][:, x0] * (1 - fx) + s[y1][:, x1] * fx) * fy
    assert np.abs(big - ref).max() <= 1.0


def test_apply_blends_with_the_tables_and_keeps_the_frame():
    f = _frame()
    keep = f.copy()
    dmap = np.tile(np.linspace(0, 255, 16).astype(np.uint8), (9, 1))
    none = depth.effect_tables(Adjustments(depth=1, depth_blend=100))
    assert np.array_equal(depth.apply(f, 64, 36, dmap, none), f)
    full = depth.effect_tables(Adjustments(depth=1))
    out = depth.apply(f, 64, 36, dmap, full)
    assert np.array_equal(f, keep)
    dy = depth.upsample(dmap, 64, 36)
    assert np.array_equal(out[:36], full.y[dy])
    dc = depth.upsample(dmap, 32, 18)
    assert np.array_equal(out[36:, 0::2], full.u[dc]) and np.array_equal(out[36:, 1::2], full.v[dc])
    half = depth.effect_tables(Adjustments(depth=1, depth_blend=50))
    mid = depth.apply(f, 64, 36, dmap, half).astype(int)
    assert np.abs(mid[:36] - (f[:36].astype(int) + full.y[dy]) / 2).max() <= 1
    with pytest.raises(ValueError):
        depth.apply(f[:-2], 64, 36, dmap, full)


# -- smoothing ----------------------------------------------------------------------------------------

def test_smoother_ignores_the_scale_and_eases_changes():
    raw = np.tile(np.linspace(0, 1, 50, dtype=np.float32), (20, 1))
    a = depth.DepthSmoother().update(raw, now=0.0)
    b = depth.DepthSmoother().update(raw * 40 - 3, now=0.0)
    assert np.array_equal(a, b) and a.min() == 0 and a.max() == 255
    s = depth.DepthSmoother()
    s.update(raw, now=0.0)
    flipped = s.update(raw[:, ::-1].copy(), now=1 / 30)  # the scene changes at once: the map eases over
    assert 60 < int(flipped[0, 0]) < 200
    assert s.update(raw[:, ::-1].copy(), now=2.0)[0, 0] > 250  # and settles
    assert s.update(np.zeros((10, 10), np.float32), now=2.1).shape == (10, 10)  # a new size starts over


def test_model_size_keeps_the_shape_in_multiples_of_14():
    assert depth.model_size(1920, 1080, depth.GPU_LONG) == (364, 210)
    assert depth.model_size(1080, 1920, depth.GPU_LONG) == (210, 364)
    assert depth.model_size(1280, 720, depth.CPU_LONG) == (266, 154)
    assert depth.model_size(720, 720, depth.CPU_LONG) == (266, 266)


# -- the estimator thread -----------------------------------------------------------------------------

def test_estimator_runs_the_model_off_the_video_thread_latest_wins():
    backend = FakeBackend()
    est = depth.DepthEstimator(lambda: backend)
    assert not est.offer(_frame(), 64, 36) and est.latest() is None  # the model isn't loaded yet
    est.start()
    try:
        assert _wait(lambda: est.ready)
        assert _wait(lambda: est.offer(_frame(), 64, 36))
        assert _wait(lambda: est.latest() is not None)
        m = est.latest()
        assert m.data.shape == (14, 28) and m.provider == "CPU" and est.provider == "CPU"
        assert backend.calls[0] == (14, 28, 3)
        assert m.data[:, 0].max() < 40 and m.data[:, -1].min() > 215  # bright right = near
        est.reset()
        assert est.latest() is None
    finally:
        est.stop()
    assert not est.running


def test_estimator_rate_limit():
    backend = FakeBackend()
    backend.max_fps = 2.0
    est = depth.DepthEstimator(lambda: backend)
    est.start()
    try:
        assert _wait(lambda: est.offer(_frame(), 64, 36))
        assert _wait(lambda: est.latest() is not None)
        assert not est.offer(_frame(), 64, 36)  # half a second until the next one
    finally:
        est.stop()


def test_estimator_reports_a_failing_model_once():
    errors = []

    def broken():
        raise RuntimeError("no such provider")

    est = depth.DepthEstimator(broken)
    est.on_error = errors.append
    est.start()
    assert _wait(lambda: errors)
    assert "could not start" in errors[0] and est.error and not est.running
    est.stop()

    class Crashing(FakeBackend):
        def run(self, rgb):
            raise RuntimeError("device lost")

    errors.clear()
    est = depth.DepthEstimator(Crashing)
    est.on_error = errors.append
    est.start()
    assert _wait(lambda: est.offer(_frame(), 64, 36))
    assert _wait(lambda: errors) and "device lost" in errors[0] and est.latest() is None
    est.stop()


# -- the download -------------------------------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def _opener(data):
    return lambda req, timeout=None: FakeResponse(data)


def test_download_checks_the_hash_and_renames_into_place(tmp_path):
    data = os.urandom(300_000)
    dest = tmp_path / "m" / "model.onnx"
    seen = []
    got = real_download(dest, progress=lambda d, t: seen.append((d, t)), opener=_opener(data),
                        sha256=hashlib.sha256(data).hexdigest())
    assert got == dest and dest.read_bytes() == data and seen[-1] == (300_000, 300_000)
    assert not list(dest.parent.glob("*.part"))


def test_download_rejects_a_wrong_file_and_can_be_cancelled(tmp_path):
    dest = tmp_path / "model.onnx"
    with pytest.raises(depth.DownloadError, match="checksum"):
        real_download(dest, opener=_opener(b"not the model"), sha256="0" * 64)
    assert not dest.exists() and not list(tmp_path.glob("*.part"))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(depth.DownloadCancelled):
        real_download(dest, cancel=cancel, opener=_opener(b"x" * 1000), sha256="0" * 64)
    assert not dest.exists() and not list(tmp_path.glob("*.part"))

    def offline(req, timeout=None):
        raise OSError("no network")

    with pytest.raises(depth.DownloadError, match="no network"):
        real_download(dest, opener=offline)


def test_model_ready_needs_the_whole_file(tmp_path):
    p = tmp_path / "m.onnx"
    assert not depth.model_ready(p)
    p.write_bytes(b"x" * 10)
    assert not depth.model_ready(p)
    assert not depth.model_ready()  # conftest: an empty models folder


# -- settings and the pipeline ------------------------------------------------------------------------

def test_depth_settings_are_spatial_and_saved_with_presets():
    for key in depth.KEYS:
        assert SLIDERS_BY_KEY[key].spatial and SLIDERS_BY_KEY[key].section == depth.SECTION and key not in FRAME_KEYS
    adj = Adjustments(depth=1, depth_mode=1, depth_fog=30, depth_fog_colour=2, exposure=0.5)
    assert adj.colour_part() == Adjustments(exposure=0.5)  # never re-bakes the colour table
    assert bake(Adjustments(depth=1, depth_blend=40).colour_part()) is None
    p = from_adjustments("Fog", adj)
    assert apply_preset(p, Adjustments()) == adj


def _pipeline(monkeypatch):
    monkeypatch.setattr(gpu, "_surface", None)  # the CPU path (test_gpu.py compares the GPU with it)
    return Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())


class FixedEstimator:
    """The pipeline's view of an estimator: a fixed map, and the frames it was offered."""

    def __init__(self, data, provider="GPU"):
        self.offered = []
        self.map = depth.DepthMap(data, 1, provider)
        self.resets = 0

    def offer(self, buf, w, h):
        self.offered.append(buf[:h].copy())
        return True

    def latest(self):
        return self.map

    def reset(self):
        self.resets += 1


def test_pipeline_applies_depth_after_the_effects_and_before_the_bars(monkeypatch):
    p = _pipeline(monkeypatch)
    f = _frame(64, 36)
    dmap = np.tile(np.linspace(0, 255, 16).astype(np.uint8), (9, 1))
    est = FixedEstimator(dmap)
    tables = depth.effect_tables(Adjustments(depth=1))
    p.set_depth(est, tables)
    p.set_aspect(1.0)
    stats = []
    p.on_stats = stats.append
    buf, w, h, changed = p._transformed(av.VideoFrame.from_ndarray(f, format="nv12"))
    kind, start, size = letterbox_bars(w, h, 1.0)
    assert changed and (buf[:h, :start] == 16).all()  # the bars are drawn over the depth colours
    expect = depth.apply(f, w, h, dmap, tables)
    assert np.array_equal(buf[:h, start:start + size], expect[:h, start:start + size])
    assert np.array_equal(est.offered[0], f[:36])  # the model sees the frame before depth (and bars)
    p._emit_stats(30.0, 0.0, False, "")
    assert stats[-1]["depth"] == "GPU"
    p.start_source(type("S", (), {"open": lambda s: (_ for _ in ()).throw(RuntimeError("x")), "name": "s"})())
    p.disconnect()
    assert est.resets == 1  # a new source starts the smoothing over
    p.set_depth(None, tables)
    buf, *_ = p._transformed(av.VideoFrame.from_ndarray(f, format="nv12"))
    p._emit_stats(30.0, 0.0, False, "")
    assert "depth" not in stats[-1]


def test_pipeline_without_a_map_yet_leaves_the_frame(monkeypatch):
    p = _pipeline(monkeypatch)
    f = _frame(64, 36)
    est = FixedEstimator(np.zeros((9, 16), np.uint8))
    est.map = None
    p.set_depth(est, depth.effect_tables(Adjustments(depth=1)))
    buf, w, h, changed = p._transformed(av.VideoFrame.from_ndarray(f, format="nv12"))
    assert not changed and np.array_equal(buf, f) and len(est.offered) == 1


# -- the real model (only where it has been downloaded) -------------------------------------------------

@pytest.mark.skipif(not REAL_MODEL.is_file(), reason="the depth model is not on this PC")
def test_real_model_on_the_cpu_finds_the_near_parts():
    backend = depth.OnnxBackend(REAL_MODEL, prefer_gpu=False)
    assert backend.provider == "CPU"
    # a picture whose lower half is a near floor: a plain test is that the map isn't flat
    img = av.open(str(ART)).decode(video=0).__next__().to_ndarray(format="rgb24") if ART.is_file() else None
    if img is None:
        pytest.skip("no test picture")
    w, h = depth.model_size(img.shape[1], img.shape[0], backend.long_side)
    frame = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(width=w, height=h)
    raw = backend.run(frame.to_ndarray())
    assert raw.shape == (h, w) and np.isfinite(raw).all() and raw.std() > 0.01


def test_background_blur_softens_the_far_parts_and_keeps_the_near_ones():
    w, h = 320, 180
    frame = np.full((h * 3 // 2, w), 128, np.uint8)
    frame[:h] = np.where(((np.arange(w)[None] // 4) + (np.arange(h)[:, None] // 4)) % 2 == 0, 220, 30)
    dmap = np.zeros((18, 32), np.uint8)
    dmap[:, :16] = 255  # left half near, right half far
    t = depth.effect_tables(Adjustments(depth=1, depth_mode=depth.BLUR))
    assert t.blur == 2.0 and t.alpha[255] == 0 and t.alpha[0] == 256
    out = depth.apply(frame, w, h, dmap, t)
    assert (out[:h, :120] == frame[:h, :120]).all()  # near: sharp
    far = out[:h, 220:]
    assert far.std() < frame[:h, 220:].std() / 3 and abs(int(far.mean()) - 125) < 10  # far: soft, same brightness
    softer = depth.apply(frame, w, h, dmap, depth.effect_tables(Adjustments(depth=1, depth_mode=depth.BLUR,
                                                                            depth_blur=100)))
    assert softer[:h, 220:].std() <= far.std()
    assert depth.blur_level(0) == 2.0 and depth.blur_level(100) == 5.0


def test_blur_levels_halve_and_average():
    plane = np.array([[0, 4, 8], [4, 8, 12], [8, 12, 255]], np.uint8)
    lv = depth._mips(plane, 2)
    assert [l.shape for l in lv] == [(3, 3), (1, 1), (1, 1)]
    assert lv[1][0, 0] == 4  # (0 + 4 + 4 + 8 + 2) >> 2; the odd last row and column drop out
    flat = np.full((90, 160), 77, np.uint8)
    assert (depth.blurred(flat, 3.4) == 77).all()  # a flat picture stays flat
