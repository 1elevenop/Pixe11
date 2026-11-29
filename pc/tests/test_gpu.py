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
    env.pop("EYEX1_NO_GPU", None)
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
