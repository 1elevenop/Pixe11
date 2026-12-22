"""Make the noise removal model in phonecam/assets/voice from DeepFilterNet3's official ONNX files.

    uv run --with onnx python tools/make_voice_model.py

The official files keep no memory between calls, so they only suit whole recordings. This changes no weight: it
takes the zero padding in time away (the app gives the last frames instead) and makes the GRU states inputs and
outputs, so that the app can run one 10 ms frame at a time. It then checks that both give the same result.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
from onnx import TensorProto, helper

OUT = Path(__file__).parents[1] / "phonecam" / "assets" / "voice"
# An unchanged copy of models/DeepFilterNet3_onnx.tar.gz of https://github.com/Rikorose/DeepFilterNet
URL = "https://huggingface.co/thoratsr7/deepfilternet3-onnx/resolve/420f23f1f856f81cdcf56ae80e3ed41aa39a7b78/{}.onnx"
SHA256 = {
    "enc": "7c5399d3da8a50ebef1c1a0ae421b33376aa5e45d0e92df16da7e83c9c131916",
    "erb_dec": "ab669a1d10afe20911728b33053a452071042317a90581092b325da7b2f9d895",
    "df_dec": "23114ce3b0f6464b763ee62f7bb8aab6b2a129a21eabd5bcfe59413db05f278a",
}
FRAMES, LIMIT = 200, 1e-4


def frame_by_frame(model: onnx.ModelProto) -> onnx.ModelProto:
    out = onnx.ModelProto()
    out.CopyFrom(model)
    graph = out.graph
    for pad in [n for n in graph.node if n.op_type == "Pad"]:
        for node in graph.node:
            for i, name in enumerate(node.input):
                if name == pad.output[0]:
                    node.input[i] = pad.input[0]
        graph.node.remove(pad)
    for k, gru in enumerate(n for n in graph.node if n.op_type == "GRU"):
        gru.input[5] = f"h{k}"
        while len(gru.output) < 2:
            gru.output.append("")
        gru.output[1] = f"h{k}_next"
        graph.input.append(helper.make_tensor_value_info(f"h{k}", TensorProto.FLOAT, [1, 1, 256]))
        graph.output.append(helper.make_tensor_value_info(f"h{k}_next", TensorProto.FLOAT, [1, 1, 256]))
    del graph.value_info[:]  # shapes of the old graph
    return out


def session(model: onnx.ModelProto) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.log_severity_level = 3
    return ort.InferenceSession(model.SerializeToString(), options, providers=["CPUExecutionProvider"])


def named(s: ort.InferenceSession, **inputs) -> dict[str, np.ndarray]:
    return dict(zip([o.name for o in s.get_outputs()], s.run(None, inputs)))


def largest_difference(old: dict, new: dict) -> float:
    rng = np.random.default_rng(0)
    erb = rng.normal(size=(1, 1, FRAMES, 32)).astype(np.float32)
    spec = rng.normal(scale=0.5, size=(1, 2, FRAMES, 96)).astype(np.float32)
    skips = ("emb", "e3", "e2", "e1", "e0")
    enc = named(old["enc"], feat_erb=erb, feat_spec=spec)
    mask = old["erb_dec"].run(None, {k: enc[k] for k in skips})[0]
    coefs = old["df_dec"].run(None, {"emb": enc["emb"], "c0": enc["c0"]})[0]

    erb, spec = (np.pad(x, ((0, 0), (0, 0), (2, 0), (0, 0))) for x in (erb, spec))
    c0 = np.zeros((1, 64, 5, enc["c0"].shape[3]), np.float32)
    states = {k: {f"h{i}": np.zeros((1, 1, 256), np.float32) for i in range(n)}
              for k, n in (("enc", 1), ("erb_dec", 2), ("df_dec", 2))}

    def run(name: str, **inputs) -> tuple[np.ndarray, dict]:
        out = named(new[name], **inputs, **states[name])
        states[name] = {h: out[f"{h}_next"] for h in states[name]}
        return next(iter(out.values())), out

    worst = 0.0
    for t in range(FRAMES):
        _, e = run("enc", feat_erb=erb[:, :, t:t + 3], feat_spec=spec[:, :, t:t + 3])
        m, _ = run("erb_dec", **{k: e[k] for k in skips})
        c0 = np.concatenate([c0[:, :, 1:], e["c0"]], axis=2)
        c, _ = run("df_dec", emb=e["emb"], c0=c0)
        worst = max(worst, np.abs(m - mask[:, :, t:t + 1]).max(), np.abs(c - coefs[:, t:t + 1]).max())
    return float(worst)


def main() -> int:
    old, new = {}, {}
    for name, digest in SHA256.items():
        with urllib.request.urlopen(URL.format(name), timeout=60) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != digest:
            print(f"{name}.onnx is not the expected file")
            return 1
        old[name] = onnx.load_from_string(data)
        new[name] = frame_by_frame(old[name])
    worst = largest_difference({k: session(m) for k, m in old.items()}, {k: session(m) for k, m in new.items()})
    print(f"largest difference over {FRAMES} frames: {worst:.1e}")
    if worst > LIMIT:
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    for name, model in new.items():
        onnx.save(model, OUT / f"{name}.onnx")
        print(f"{name}.onnx: {(OUT / f'{name}.onnx').stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
