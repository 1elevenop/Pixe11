"""Noise removal for the phone's microphone (phonecam/voice.py)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

MODELS = Path(__file__).parents[1] / "phonecam" / "assets" / "voice"


def test_model_files_run_one_frame_and_return_states():
    ort = pytest.importorskip("onnxruntime")

    def run(name, **inputs):
        session = ort.InferenceSession(str(MODELS / f"{name}.onnx"), providers=["CPUExecutionProvider"])
        assert {i.name for i in session.get_inputs()} == set(inputs)
        out = session.run(None, {k: np.zeros(shape, np.float32) for k, shape in inputs.items()})
        return dict(zip([o.name for o in session.get_outputs()], out)), [o.shape for o in out]

    state = (1, 1, 256)
    enc, shapes = run("enc", feat_erb=(1, 1, 3, 32), feat_spec=(1, 2, 3, 96), h0=state)
    assert list(enc)[:7] == ["e0", "e1", "e2", "e3", "emb", "c0", "lsnr"]
    assert shapes[7:] == [state]
    assert enc["emb"].shape == (1, 1, 512)
    _, shapes = run("erb_dec", **{k: enc[k].shape for k in ("emb", "e3", "e2", "e1", "e0")}, h0=state, h1=state)
    assert shapes[0] == (1, 1, 1, 32) and shapes[-2:] == [state, state]
    c0 = enc["c0"].shape
    _, shapes = run("df_dec", emb=(1, 1, 512), c0=(1, 64, 5, c0[3]), h0=state, h1=state)
    assert shapes[0] == (1, 1, 96, 10) and shapes[-2:] == [state, state]
