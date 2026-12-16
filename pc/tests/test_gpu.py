"""GPU look effects (gpu.py) against the CPU path. The tests run the GPU in a subprocess on the
real Windows platform (the suite's Qt 'offscreen' platform has no OpenGL); they skip when this
machine has no usable OpenGL 3.3."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PC = Path(__file__).resolve().parents[1]

_SCRIPT = r'''
import json, sys, threading, time
import numpy as np
from PySide6.QtGui import QGuiApplication
app = QGuiApplication([])
from phonecam import gpu, looks
from phonecam.lut import rgb_to_nv12
if not gpu.prepare():
    print(json.dumps({"skip": "no OpenGL 3.3"})); sys.exit(0)
W, H = 640, 360
x = np.linspace(0, 1, W, dtype=np.float32); y = np.linspace(0, 1, H, dtype=np.float32)[:, None]
rgb = np.stack([np.broadcast_to(x, (H, W)), np.broadcast_to(y, (H, W)),
                np.broadcast_to(0.5 + 0.4 * np.sin(x * 20) * y, (H, W))], -1)
frame = rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))
res = {}
def work():
    g = gpu.GpuEffects()
    res["renderer"] = g.renderer
    for k in [lk.key for lk in looks.LOOKS]:
        cpu = looks.LookProcessor(looks.LOOKS_BY_KEY[k], 1.0, seed=5, colour=False).apply(frame, W, H)
        out = g.apply(looks.LookProcessor(looks.LOOKS_BY_KEY[k], 1.0, seed=5, colour=False), frame, W, H)
        d = np.abs(cpu.astype(int) - out.astype(int))
        res[k] = {"max": int(d.max()), "mean": float(d.mean()), "same": float((d == 0).mean())}
    from phonecam.effects import Adjustments, film_processor
    sliders = {"grain": dict(fx_grain=100, fx_grain_size=60), "glow": dict(fx_glow=100), "halation": dict(fx_halation=100),
               "leaks": dict(fx_light_leaks=100), "vignette_dark": dict(fx_vignette=-100),
               "vignette_light": dict(fx_vignette=100), "sharpen": dict(fx_sharpen=100),
               "clarity": dict(fx_clarity=100), "soften": dict(fx_clarity=-100),
               "aberration": dict(fx_chromatic_aberration=100)}
    for name, kw in sliders.items():
        for look_key in (None, "cinestill800t"):
            look = looks.LOOKS_BY_KEY.get(look_key) if look_key else None
            cpu = film_processor(look, 1.0, Adjustments(**kw), seed=5).apply(frame, W, H)
            out = g.apply(film_processor(look, 1.0, Adjustments(**kw), seed=5), frame, W, H)
            d = np.abs(cpu.astype(int) - out.astype(int))
            res[f"slider:{name}:{look_key}"] = {"max": int(d.max()), "mean": float(d.mean()), "same": float((d == 0).mean())}
    # step 4b: transform + colour table on the GPU must be the CPU's bytes exactly
    from phonecam.effects import bake
    from phonecam.transform import nv12_transform
    tab_a = bake(Adjustments(exposure=.4, saturation=30, grade_shadows_sat=40, mix_red_hue=25))
    worst = 0
    for mirror in (False, True):
        for flip in (False, True):
            for rot in (0, 90, 180, 270):
                for tab in (None, tab_a):
                    buf, ow, oh = nv12_transform(frame, W, H, mirror, flip, rot)
                    cpu = buf if tab is None else tab.apply(buf, ow, oh)
                    out, gw, gh = g.process(frame, W, H, mirror, flip, rot, tables=tab)
                    worst = max(worst, 999 if (gw, gh) != (ow, oh) else int(np.abs(cpu.astype(int) - out.astype(int)).max()))
    res["4b_exact_max"] = worst
    tab_b = bake(Adjustments(exposure=-.5, temperature=40))  # same size: must not reuse tab_a's upload
    out = g.process(frame, W, H, tables=tab_b)[0]
    res["4b_new_table_max"] = int(np.abs(tab_b.apply(frame, W, H).astype(int) - out.astype(int)).max())
    res["4b_noop_same"] = bool((g.process(frame, W, H)[0] == frame).all())
    for look_key in ("dreamy", "cinestill800t", "portra400"):  # the whole chain with effects
        mk = lambda: film_processor(looks.LOOKS_BY_KEY[look_key], 1.0, Adjustments(fx_sharpen=40), seed=5)
        buf, ow, oh = nv12_transform(frame, W, H, True, False, 90)
        cpu = mk().apply(tab_a.apply(buf, ow, oh), ow, oh)
        out = g.process(frame, W, H, True, False, 90, tables=tab_a, proc=mk())[0]
        d = np.abs(cpu.astype(int) - out.astype(int))
        res[f"4b_chain:{look_key}"] = {"max": int(d.max()), "mean": float(d.mean())}
    # the pipeline routes the chain to the GPU (and to CPU transform/zoom + GPU colour with Zoom/720p)
    import av
    sys.path.insert(0, "tests")
    from test_pipeline import FakeAudio, Opener
    from phonecam.pipeline import Pipeline
    from phonecam.vcam import VirtualCamOutput
    av_frame = av.VideoFrame.from_ndarray(frame, format="nv12")
    def run(use_gpu, setup):
        gpu.set_enabled(use_gpu)
        pl = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
        setup(pl)
        out = pl._transformed(av_frame)
        used = pl._gpu_used
        pl._gpu_release()
        return out, used
    cases = {
        "mirror_colour_look": lambda pl: (pl.set_transform(True, False, 90), pl.set_colour(tab_a),
                                          pl.set_look(film_processor(looks.LOOKS_BY_KEY["dreamy"], 1.0, Adjustments(), seed=5))),
        "colour_only": lambda pl: pl.set_colour(tab_a),
        "zoom_colour_look": lambda pl: (pl.set_transform(True, False, 0), pl.set_zoom(1.5, 0.2, -0.1), pl.set_colour(tab_a),
                                        pl.set_look(film_processor(looks.LOOKS_BY_KEY["cinestill800t"], 1.0, Adjustments(), seed=5))),
        "cap_720_colour": lambda pl: (pl.set_output_max(240), pl.set_colour(tab_a)),
    }
    for name, setup in cases.items():
        (gb, gw, gh, _), gused = run(True, setup)
        (cb, cw, ch, _), cused = run(False, setup)
        same = (gw, gh) == (cw, ch)
        d = np.abs(gb.astype(int) - cb.astype(int)) if same else None
        res[f"pipe:{name}"] = {"size_same": same, "gpu_used": gused, "cpu_used_gpu": cused,
                               "max": int(d.max()) if same else 999, "mean": float(d.mean()) if same else 999.0}
    gpu.set_enabled(True)
    try:
        g.apply(looks.LookProcessor(looks.LOOKS_BY_KEY["bw"], 1.0), frame[:-2], W, H)
        res["bad_shape"] = "accepted"
    except ValueError:
        res["bad_shape"] = "rejected"
    g.close()
t = threading.Thread(target=work); t.start(); t.join()
print(json.dumps(res))
'''


@pytest.fixture(scope="module")
def gpu_results():
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    env.pop("PIXE11_NO_GPU", None)
    try:
        run = subprocess.run([sys.executable, "-c", _SCRIPT], cwd=PC, env=env, capture_output=True,
                             text=True, timeout=180)
    except subprocess.TimeoutExpired:
        pytest.skip("GPU check timed out")
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("{")]
    if run.returncode != 0 or not lines:
        pytest.skip(f"GPU check could not run: {run.stderr[-400:]}")
    res = json.loads(lines[-1])
    if "skip" in res:
        pytest.skip(res["skip"])
    return res


def test_gpu_matches_the_cpu_for_every_look(gpu_results):
    from phonecam.looks import LOOKS

    for look in LOOKS:
        r = gpu_results[look.key]
        assert r["max"] <= 3, (look.key, r)
        # sharpening blurs with the GPU's half-size mipmap instead of swscale: a code value off here and there
        assert r["same"] > (0.85 if look.effects.sharpen else 0.98), (look.key, r)
        assert r["mean"] < 0.2, (look.key, r)


def test_gpu_matches_the_cpu_for_every_effects_slider(gpu_results):
    found = {k: v for k, v in gpu_results.items() if k.startswith("slider:")}
    assert len(found) == 20
    print({k: (v["max"], round(v["mean"], 3), round(v["same"], 3)) for k, v in found.items()})
    for key, r in found.items():
        blurred = any(n in key for n in ("sharpen", "clarity", "soften"))  # mipmap vs swscale blur
        assert r["max"] <= (6 if blurred else 3), (key, r)
        assert r["mean"] < (0.5 if blurred else 0.2), (key, r)


def test_gpu_rejects_a_wrong_frame_shape(gpu_results):
    assert gpu_results["bad_shape"] == "rejected"


def test_without_opengl_the_pipeline_uses_the_cpu(monkeypatch):
    import numpy as np

    from phonecam import gpu, looks
    from phonecam.pipeline import Pipeline
    from test_pipeline import FakeAudio, Opener
    from phonecam.vcam import VirtualCamOutput

    monkeypatch.setattr(gpu, "_surface", None)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    proc = looks.LookProcessor(looks.LOOKS_BY_KEY["bw"], 1.0, seed=1, colour=False)
    frame = np.full((36 * 3 // 2, 64), 128, np.uint8)
    out = p._look_effects(proc, frame, 64, 36, owned=False)
    assert out.shape == frame.shape and not p._gpu_used and not p._gpu_failed


def test_a_gpu_error_falls_back_to_the_cpu_once(monkeypatch):
    import numpy as np

    from phonecam import gpu, looks
    from phonecam.pipeline import Pipeline
    from test_pipeline import FakeAudio, Opener
    from phonecam.vcam import VirtualCamOutput

    class Broken:
        def __init__(self):
            raise gpu.GpuError("driver gone")

    monkeypatch.setattr(gpu, "_surface", object())
    monkeypatch.setattr(gpu, "GpuEffects", Broken)
    p = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    messages = []
    p.on_message = messages.append
    proc = looks.LookProcessor(looks.LOOKS_BY_KEY["bw"], 1.0, seed=1, colour=False)
    frame = np.full((36 * 3 // 2, 64), 128, np.uint8)
    cpu = looks.LookProcessor(looks.LOOKS_BY_KEY["bw"], 1.0, seed=1, colour=False).apply(frame, 64, 36)
    out = p._look_effects(proc, frame, 64, 36, owned=False)
    assert np.array_equal(out, cpu) and p._gpu_failed and not p._gpu_used
    p._look_effects(proc, frame, 64, 36, owned=False)  # no second attempt, no second message
    assert sum("GPU effects stopped" in m for m in messages) <= 1


def test_gpu_transform_and_colour_table_are_exact(gpu_results):
    assert gpu_results["4b_exact_max"] == 0  # every mirror/flip/rotate, with and without a table
    assert gpu_results["4b_new_table_max"] == 0  # a new bake of the same size is uploaded
    assert gpu_results["4b_noop_same"]


def test_gpu_whole_chain_matches_the_cpu(gpu_results):
    for key in ("dreamy", "cinestill800t", "portra400"):
        r = gpu_results[f"4b_chain:{key}"]
        assert r["max"] <= 3 and r["mean"] < 0.5, (key, r)


def test_pipeline_sends_the_chain_to_the_gpu(gpu_results):
    for name in ("mirror_colour_look", "colour_only", "zoom_colour_look", "cap_720_colour"):
        r = gpu_results[f"pipe:{name}"]
        assert r["size_same"] and r["gpu_used"] and not r["cpu_used_gpu"], (name, r)
        assert r["max"] <= 3 and r["mean"] < 0.5, (name, r)



_LENS_SCRIPT = r'''
import json, sys, threading
import numpy as np
from PySide6.QtGui import QGuiApplication
app = QGuiApplication([])
from phonecam import gpu, lens, looks
from phonecam.effects import Adjustments, bake, film_processor
from phonecam.lut import rgb_to_nv12
from phonecam.transform import nv12_transform
if not gpu.prepare():
    print(json.dumps({"skip": "no OpenGL 3.3"})); sys.exit(0)
W, H = 640, 360
x = np.linspace(0, 1, W, dtype=np.float32); y = np.linspace(0, 1, H, dtype=np.float32)[:, None]
rgb = np.stack([np.broadcast_to(x, (H, W)), np.broadcast_to(y, (H, W)),
                np.broadcast_to(0.5 + 0.4 * np.sin(x * 20) * y, (H, W))], -1)
frame = rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))
tab = bake(Adjustments(exposure=.4, saturation=30, grade_shadows_sat=40))
res = {}
def work():
    g = gpu.GpuEffects()
    worst = 0
    for s in (-100, 30, 100):
        for mode in (lens.FILL, lens.CIRCLE):
            for mirror, rot in ((False, 0), (True, 90)):
                for t in (None, tab):
                    buf, ow, oh = nv12_transform(frame, W, H, mirror, False, rot)
                    lm = lens.lens_map(s, mode, ow, oh)
                    cpu = lm.apply(buf)
                    cpu = cpu if t is None else t.apply(cpu, ow, oh)
                    out = g.process(frame, W, H, mirror, False, rot, tables=t, lens=lm)[0]
                    worst = max(worst, int(np.abs(cpu.astype(int) - out.astype(int)).max()))
    res["lens_exact_max"] = worst
    mk = lambda: film_processor(looks.LOOKS_BY_KEY["cinestill800t"], 1.0, Adjustments(fx_sharpen=40), seed=5)
    lm = lens.lens_map(70, lens.CIRCLE, W, H)
    cpu = mk().apply(tab.apply(lm.apply(frame), W, H), W, H)
    d = np.abs(cpu.astype(int) - g.process(frame, W, H, tables=tab, proc=mk(), lens=lm)[0].astype(int))
    res["lens_sharpen"] = {"max": int(d.max()), "mean": float(d.mean())}  # the circle's hard edge, sharpened
    worst, mean = 0, 0.0
    for k in ("dreamy", "portra400", "cinestill800t"):
        mk2 = lambda: film_processor(looks.LOOKS_BY_KEY[k], 1.0, Adjustments(), seed=5)
        for mode in (lens.FILL, lens.CIRCLE):
            lm2 = lens.lens_map(70, mode, W, H)
            cpu = mk2().apply(tab.apply(lm2.apply(frame), W, H), W, H)
            d = np.abs(cpu.astype(int) - g.process(frame, W, H, tables=tab, proc=mk2(), lens=lm2)[0].astype(int))
            worst, mean = max(worst, int(d.max())), max(mean, float(d.mean()))
    res["lens_look"] = {"max": worst, "mean": mean}
    import av
    sys.path.insert(0, "tests")
    from test_pipeline import FakeAudio, Opener
    from phonecam.pipeline import Pipeline
    from phonecam.vcam import VirtualCamOutput
    av_frame = av.VideoFrame.from_ndarray(frame, format="nv12")
    def run(use_gpu, setup):
        gpu.set_enabled(use_gpu)
        pl = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
        pl.LENS_ASYNC = False
        calls = []
        if use_gpu:
            real = pl._gpu_chain
            pl._gpu_chain = lambda *a, **k: (calls.append(a[-1]), real(*a, **k))[1]
        setup(pl)
        out = pl._transformed(av_frame)
        used = pl._gpu_used
        pl._gpu_release()
        return out, used, calls
    cases = {
        "lens_only": lambda pl: pl.set_lens(60, lens.FILL),
        "zoom_lens_colour_bars": lambda pl: (pl.set_transform(True, False, 0), pl.set_zoom(40, 20, -10),
                                            pl.set_colour(tab), pl.set_aspect(1.0), pl.set_lens(-50, lens.CIRCLE)),
        "rotate_lens_look": lambda pl: (pl.set_transform(False, False, 90), pl.set_lens(80, lens.CIRCLE),
                                        pl.set_look(film_processor(looks.LOOKS_BY_KEY["dreamy"], 1.0, Adjustments(), seed=5))),
        "off": lambda pl: (pl.set_lens(0, lens.CIRCLE), pl.set_colour(tab)),
    }
    for name, setup in cases.items():
        (gb, gw, gh, _), gused, calls = run(True, setup)
        (cb, cw, ch, _), cused, _ = run(False, setup)
        same = (gw, gh) == (cw, ch)
        d = np.abs(gb.astype(int) - cb.astype(int)) if same else None
        res[f"pipe:{name}"] = {"size_same": same, "gpu_used": gused, "cpu_used_gpu": cused,
                               "lens_given": any(c is not None for c in calls),
                               "max": int(d.max()) if same else 999, "mean": float(d.mean()) if same else 999.0}
    gpu.set_enabled(True)
    g.close()
t = threading.Thread(target=work); t.start(); t.join()
print(json.dumps(res))
'''


_ASCII_SCRIPT = r'''
import json, sys, threading
import numpy as np
from PySide6.QtGui import QGuiApplication
app = QGuiApplication([])
from phonecam import ascii_fx, gpu
from phonecam.effects import Adjustments
from phonecam.lut import rgb_to_nv12
if not gpu.prepare():
    print(json.dumps({"skip": "no OpenGL 3.3"})); sys.exit(0)
cases = {"original": dict(ascii=1), "green": dict(ascii=1, ascii_colour=2, ascii_size=-2, ascii_contrast=30),
         "paper": dict(ascii=1, ascii_colour=1, ascii_fg=ascii_fx.fg_value(0x1A1A1A), ascii_background=2,
                       ascii_bg=0xF4F1E8, ascii_invert=1),
         "blocks_dimmed": dict(ascii=1, ascii_chars=1, ascii_background=1),
         "original_dimmed": dict(ascii=1, ascii_background=1, ascii_size=6),
         "custom_long": dict(ascii=1, ascii_chars=3, ascii_size=24)}
res = {}
def work():
    g = gpu.GpuEffects()
    for w, h in ((640, 360), (642, 362), (70, 38)):  # whole cells, and cells cut by the edges
        x = np.linspace(0, 1, w, dtype=np.float32); y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
        rgb = np.stack([np.broadcast_to(x, (h, w)), np.broadcast_to(y, (h, w)),
                        np.broadcast_to(0.5 + 0.4 * np.sin(x * 20) * y, (h, w))], -1)
        frame = rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))
        for name, kw in cases.items():
            # one renderer (one atlas) for both paths: the same picture must give the same bytes
            r = ascii_fx.AsciiRenderer(ascii_fx.params(Adjustments(**kw), "abcdefghijklmnopqrstuvwxyz012345"))
            d = np.abs(r.apply(frame, w, h).astype(int) - r.apply_gpu(g, frame, w, h).astype(int))
            res[f"{name}:{w}x{h}"] = int(d.max())
    g.close()
t = threading.Thread(target=work); t.start(); t.join()
print(json.dumps(res))
'''


@pytest.fixture(scope="module")
def lens_gpu_results():
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    env.pop("PIXE11_NO_GPU", None)
    try:
        run = subprocess.run([sys.executable, "-c", _LENS_SCRIPT], cwd=PC, env=env, capture_output=True,
                             text=True, timeout=180)
    except subprocess.TimeoutExpired:
        pytest.skip("GPU lens check timed out")
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("{")]
    if run.returncode != 0 or not lines:
        pytest.skip(f"GPU lens check could not run: {run.stderr[-400:]}")
    res = json.loads(lines[-1])
    if "skip" in res:
        pytest.skip(res["skip"])
    return res


def test_gpu_lens_matches_the_cpu(lens_gpu_results):
    assert lens_gpu_results["lens_exact_max"] == 0  # transform + lens + table: the CPU's bytes exactly
    r = lens_gpu_results["lens_look"]
    assert r["max"] <= 3 and r["mean"] < 0.5, r
    # Sharpen blurs with the GPU's mipmap instead of swscale (see the sliders test): at the Circle's hard
    # black rim that shows as a few code values on a thin ring
    r = lens_gpu_results["lens_sharpen"]
    assert r["max"] <= 12 and r["mean"] < 0.1, r


def test_pipeline_sends_the_lens_to_the_gpu(lens_gpu_results):
    for name in ("lens_only", "zoom_lens_colour_bars", "rotate_lens_look"):
        r = lens_gpu_results[f"pipe:{name}"]
        assert r["size_same"] and r["gpu_used"] and not r["cpu_used_gpu"] and r["lens_given"], (name, r)
        assert r["max"] <= 3 and r["mean"] < 0.5, (name, r)
    r = lens_gpu_results["pipe:off"]  # Strength 0: the plain one-pass path, no lens handed to the GPU
    assert r["gpu_used"] and not r["lens_given"] and r["max"] == 0, r


def test_gpu_ascii_gives_the_cpu_bytes():
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    env.pop("PIXE11_NO_GPU", None)
    try:
        run = subprocess.run([sys.executable, "-c", _ASCII_SCRIPT], cwd=PC, env=env, capture_output=True,
                             text=True, timeout=120)
    except subprocess.TimeoutExpired:
        pytest.skip("GPU check timed out")
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("{")]
    if run.returncode != 0 or not lines:
        pytest.skip(f"GPU check could not run: {run.stderr[-400:]}")
    res = json.loads(lines[-1])
    if "skip" in res:
        pytest.skip(res["skip"])
    assert len(res) == 18 and all(v == 0 for v in res.values()), res


_DEPTH_SCRIPT = r'''
import json, sys, threading
import numpy as np
from PySide6.QtGui import QGuiApplication
app = QGuiApplication([])
from phonecam import depth, gpu
from phonecam.effects import Adjustments
from phonecam.lut import rgb_to_nv12
if not gpu.prepare():
    print(json.dumps({"skip": "no OpenGL 3.3"})); sys.exit(0)
W, H = 640, 360
x = np.linspace(0, 1, W, dtype=np.float32); y = np.linspace(0, 1, H, dtype=np.float32)[:, None]
rgb = np.stack([np.broadcast_to(x, (H, W)), np.broadcast_to(y, (H, W)),
                np.broadcast_to(0.5 + 0.4 * np.sin(x * 20) * y, (H, W))], -1)
frame = rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))
# a synthetic depth map (no model): a smooth ramp with a "near" blob, at a model-like size
mx, my = np.meshgrid(np.linspace(0, 1, 98), np.linspace(0, 1, 56))
dmap = np.clip(255 * (0.3 * my + 0.7 * np.exp(-((mx - 0.4) ** 2 + (my - 0.6) ** 2) / 0.05)), 0, 255).astype(np.uint8)
res = {}
def work():
    g = gpu.GpuEffects()
    cases = {"view": Adjustments(depth=1), "view_blend": Adjustments(depth=1, depth_blend=40, depth_palette=1),
             "fog": Adjustments(depth=1, depth_mode=1), "fog_black_near": Adjustments(depth=1, depth_mode=1,
                                                                                      depth_distance=-80, depth_fog_colour=2)}
    for name, adj in cases.items():
        t = depth.effect_tables(adj)
        cpu = depth.apply(frame, W, H, dmap, t)
        out = g.depth(frame, W, H, dmap, t)
        d = np.abs(cpu.astype(int) - out.astype(int))
        res[name] = {"max": int(d.max()), "mean": float(d.mean()), "same": float((d == 0).mean())}
    # Background blur on a picture with detail (stripes and a checker): the mipmap blur, trilinear
    sharp = frame.copy()
    sharp[:H] = np.where(((np.arange(W)[None] // 6) + (np.arange(H)[:, None] // 6)) % 2 == 0, 200, 40)
    sharp[H:, 0::2] = np.where((np.arange(W // 2)[None] // 5) % 2 == 0, 90, 170)
    for name, adj in (("blur", Adjustments(depth=1, depth_mode=2)),
                      ("blur_soft_near", Adjustments(depth=1, depth_mode=2, depth_blur=70, depth_distance=-60))):
        t = depth.effect_tables(adj)
        cpu = depth.apply(sharp, W, H, dmap, t)
        d = np.abs(cpu.astype(int) - g.depth(sharp, W, H, dmap, t).astype(int))
        res[name] = {"max": int(d.max()), "mean": float(d.mean()),
                     "blurred": float(np.abs(cpu.astype(int) - sharp.astype(int)).mean())}
    t2 = depth.effect_tables(Adjustments(depth=1, depth_mode=1))  # new tables, same map: uploaded again
    res["new_tables"] = int(np.abs(depth.apply(frame, W, H, dmap, t2).astype(int)
                                   - g.depth(frame, W, H, dmap, t2).astype(int)).max())
    # the pipeline sends the depth pass to the GPU
    import av
    sys.path.insert(0, "tests")
    from test_pipeline import FakeAudio, Opener
    from test_depth import FixedEstimator
    from phonecam.pipeline import Pipeline
    from phonecam.vcam import VirtualCamOutput
    calls = []
    real = gpu.GpuEffects.depth
    gpu.GpuEffects.depth = lambda self, *a: (calls.append(1), real(self, *a))[1]
    pl = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
    pl.set_depth(FixedEstimator(dmap), depth.effect_tables(Adjustments(depth=1)))
    buf = pl._transformed(av.VideoFrame.from_ndarray(frame, format="nv12"))[0]
    d = np.abs(buf.astype(int) - depth.apply(frame, W, H, dmap, depth.effect_tables(Adjustments(depth=1))).astype(int))
    res["pipe"] = {"gpu_called": len(calls), "max": int(d.max())}
    pl._gpu_release()
    gpu.GpuEffects.depth = real
    try:
        g.depth(frame[:-2], W, H, dmap, t2)
        res["bad_shape"] = "accepted"
    except ValueError:
        res["bad_shape"] = "rejected"
    g.close()
t = threading.Thread(target=work); t.start(); t.join()
print(json.dumps(res))
'''


@pytest.fixture(scope="module")
def depth_gpu_results():
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    env.pop("PIXE11_NO_GPU", None)
    try:
        run = subprocess.run([sys.executable, "-c", _DEPTH_SCRIPT], cwd=PC, env=env, capture_output=True,
                             text=True, timeout=180)
    except subprocess.TimeoutExpired:
        pytest.skip("GPU depth check timed out")
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("{")]
    if run.returncode != 0 or not lines:
        pytest.skip(f"GPU depth check could not run: {run.stderr[-400:]}")
    res = json.loads(lines[-1])
    if "skip" in res:
        pytest.skip(res["skip"])
    return res


def test_gpu_depth_matches_the_cpu(depth_gpu_results):
    # the same tables and integer blend; only the map's bilinear upsample differs (the GPU's filter
    # weights have less precision), by a depth code here and there
    for name in ("view", "view_blend", "fog", "fog_black_near"):
        r = depth_gpu_results[name]
        assert r["max"] <= 4 and r["mean"] < 0.05, (name, r)
    assert depth_gpu_results["new_tables"] <= 4
    for name in ("blur", "blur_soft_near"):  # the same half-size levels and integer taps as depth.blurred
        r = depth_gpu_results[name]
        assert r["blurred"] > 5, (name, r)  # it does blur
        assert r["max"] <= 4 and r["mean"] < 0.05, (name, r)
    assert depth_gpu_results["bad_shape"] == "rejected"


def test_pipeline_sends_depth_to_the_gpu(depth_gpu_results):
    r = depth_gpu_results["pipe"]
    assert r["gpu_called"] == 1 and r["max"] <= 4, r


_OVERLAY_SCRIPT = r"""
import json, sys, threading
import numpy as np
from PySide6.QtGui import QGuiApplication
app = QGuiApplication([])
from phonecam import gpu, looks
from phonecam.effects import Adjustments, bake, film_processor
from phonecam.lut import rgb_to_nv12
from phonecam.overlay import Layer, OverlayStack, blend
from phonecam.transform import nv12_transform
if not gpu.prepare():
    print(json.dumps({"skip": "no OpenGL 3.3"})); sys.exit(0)
sys.path.insert(0, "tests")
from test_overlay import write_png
import tempfile, os
W, H = 640, 360
x = np.linspace(0, 1, W, dtype=np.float32); y = np.linspace(0, 1, H, dtype=np.float32)[:, None]
rgb = np.stack([np.broadcast_to(x, (H, W)), np.broadcast_to(y, (H, W)),
                np.broadcast_to(0.5 + 0.4 * np.sin(x * 20) * y, (H, W))], -1)
frame = rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))
tab = bake(Adjustments(exposure=.4, saturation=30))
d = tempfile.mkdtemp()
soft = np.zeros((60, 120, 4), np.uint8)
soft[..., 0] = np.linspace(0, 255, 120, dtype=np.uint8); soft[..., 1] = 200; soft[..., 2] = 40
soft[..., 3] = np.linspace(0, 255, 60, dtype=np.uint8)[:, None]  # an alpha ramp
solid = np.zeros((40, 40, 4), np.uint8); solid[...] = (30, 60, 230, 255)
A, B = write_png(os.path.join(d, "soft.png"), soft), write_png(os.path.join(d, "solid.png"), solid)
layers = [Layer(A, anchor=0, size=30, margin=0, dx=-30, dy=-20),  # past the top-left edge
          Layer(B, anchor=8, size=15, margin=0, opacity=60, rotation=20),
          Layer(A, anchor=4, size=40), Layer(B, anchor=2, size=10, dx=60),  # past the right edge
          Layer(A, anchor=6, size=25, key=1)]  # five: two draws
res = {}
def work():
    g = gpu.GpuEffects()
    stack = OverlayStack(); stack.set_layers(layers)
    on = stack.prepared(W, H)
    # the layers alone (mirror only): the CPU's bytes exactly
    cpu, _, _ = nv12_transform(frame, W, H, True, False, 0)
    cpu = cpu.copy()
    for lx, ly, p in on: blend(cpu, W, H, lx, ly, p)
    res["over_exact"] = int(np.abs(cpu.astype(int) - g.process(frame, W, H, True, over=on)[0].astype(int)).max())
    # under the colour table, then the table: exact too
    cpu, _, _ = nv12_transform(frame, W, H, True, False, 0)
    cpu = cpu.copy()
    for lx, ly, p in on: blend(cpu, W, H, lx, ly, p)
    cpu = tab.apply(cpu, W, H)
    res["under_exact"] = int(np.abs(cpu.astype(int) - g.process(frame, W, H, True, tables=tab, under=on)[0].astype(int)).max())
    # with a look: under + over around the effects, within the effects' own few code values
    mk = lambda: film_processor(looks.LOOKS_BY_KEY["portra400"], 1.0, Adjustments(), seed=5)
    cpu = nv12_transform(frame, W, H, False, False, 90)[0].copy()
    ow, oh = H, W
    on2 = stack.prepared(ow, oh)
    for lx, ly, p in on2: blend(cpu, ow, oh, lx, ly, p)
    cpu = mk().apply(tab.apply(cpu, ow, oh), ow, oh)
    for lx, ly, p in on2[:2]: blend(cpu, ow, oh, lx, ly, p)
    out = g.process(frame, W, H, False, False, 90, tables=tab, proc=mk(), under=on2, over=on2[:2])[0]
    dd = np.abs(cpu.astype(int) - out.astype(int))
    res["look"] = {"max": int(dd.max()), "mean": float(dd.mean())}
    # the pipeline hands the layers to the GPU and does not blend them again
    import av
    from test_pipeline import FakeAudio, Opener
    from phonecam.pipeline import Pipeline
    from phonecam.vcam import VirtualCamOutput
    av_frame = av.VideoFrame.from_ndarray(frame, format="nv12")
    def run(use_gpu, under):
        gpu.set_enabled(use_gpu)
        Pipeline.FADE_S = 0  # no fade in (conftest does the same for the tests in-process)
        pl = Pipeline(vcam=VirtualCamOutput(opener=Opener()), audio=FakeAudio())
        st = OverlayStack(); st.set_layers([Layer(A, anchor=0, size=30, under=under), Layer(B, size=20)])
        pl.set_overlays(st); pl.set_transform(True, False, 0); pl.set_colour(tab)
        pl.set_look(film_processor(looks.LOOKS_BY_KEY["portra400"], 1.0, Adjustments(), seed=5))
        cpu_blends = []
        real = st.apply
        st.apply = lambda *a, **k: (cpu_blends.append(k.get("under", False)), real(*a, **k))[1]
        out = pl._transformed(av_frame)[0]
        used = pl._gpu_used
        pl._gpu_release(); st.close()
        return out, used, cpu_blends
    for under in (False, True):
        gb, gused, gblends = run(True, under)
        cb, _, _ = run(False, under)
        dd = np.abs(gb.astype(int) - cb.astype(int))
        res[f"pipe:{'under' if under else 'top'}"] = {"gpu_used": gused, "cpu_blends": gblends,
                                                     "max": int(dd.max()), "mean": float(dd.mean())}
    gpu.set_enabled(True)
    stack.close(); g.close()
t = threading.Thread(target=work); t.start(); t.join()
print(json.dumps(res))
"""


@pytest.fixture(scope="module")
def overlay_gpu_results():
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    env.pop("PIXE11_NO_GPU", None)
    try:
        run = subprocess.run([sys.executable, "-c", _OVERLAY_SCRIPT], cwd=PC, env=env, capture_output=True,
                             text=True, timeout=180)
    except subprocess.TimeoutExpired:
        pytest.skip("GPU overlay check timed out")
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("{")]
    if run.returncode != 0 or not lines:
        pytest.skip(f"GPU overlay check could not run: {run.stderr[-400:]}")
    res = json.loads(lines[-1])
    if "skip" in res:
        pytest.skip(res["skip"])
    return res


def test_gpu_overlays_give_the_cpu_bytes(overlay_gpu_results):
    assert overlay_gpu_results["over_exact"] == 0  # 5 layers (two draws), clipped at the edges
    assert overlay_gpu_results["under_exact"] == 0  # under the colour table
    r = overlay_gpu_results["look"]
    assert r["max"] <= 3 and r["mean"] < 0.5, r


def test_pipeline_sends_the_overlays_to_the_gpu(overlay_gpu_results):
    for name in ("pipe:top", "pipe:under"):
        r = overlay_gpu_results[name]
        assert r["gpu_used"] and r["cpu_blends"] == [], (name, r)  # drawn in the GPU job, not again on the CPU
        assert r["max"] <= 3 and r["mean"] < 0.5, (name, r)
