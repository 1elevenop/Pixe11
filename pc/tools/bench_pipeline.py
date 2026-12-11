"""Per-stage cost of the 1080p output chain (uv run python -m tools.bench_pipeline from pc/).

Encodes a short synthetic H.264 clip, then times decode (d3d11va and software), transform, LUT,
looks, effects and the NV12 -> BGR/RGB conversions for the virtual camera and the preview.
"""
import os, sys, time

import av
import numpy as np
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
from av.codec.hwaccel import HWAccel
from phonecam.transform import nv12_transform
from phonecam.lut import Nv12Lut, parse_cube
from phonecam import looks
from phonecam.effects import Adjustments, bake
from bench_lut import warm_cube
W, H, N = 1920, 1080, 60
enc = av.CodecContext.create("libx264", "w"); enc.width, enc.height, enc.pix_fmt = W, H, "yuv420p"
enc.framerate = 30; enc.options = {"preset": "ultrafast", "tune": "zerolatency"}
rng = np.random.default_rng(0); pkts = []
for i in range(N):
    img = np.roll(rng.integers(0, 255, (H, W, 3), np.uint8) // 4 + 100, i * 8, 1)
    pkts += enc.encode(av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p"))
pkts += enc.encode(None)
def t(label, fn, n=30):
    fn(); s = time.perf_counter()
    for _ in range(n): r = fn()
    print(f"{label:34s} {(time.perf_counter()-s)/n*1e3:6.2f} ms"); return r
for hw in (True, False):
    ctx = av.CodecContext.create("h264", "r", **({"hwaccel": HWAccel(device_type="d3d11va")} if hw else {}))
    s = time.perf_counter(); frames = []
    for p in pkts: frames += ctx.decode(p)
    el = time.perf_counter() - s
    s = time.perf_counter(); arrs = [f.to_ndarray() for f in frames]; dl = time.perf_counter() - s
    print(f"decode {'d3d11va' if hw else 'software'}: {el/len(frames)*1e3:6.2f} ms/frame, to_ndarray {dl/len(frames)*1e3:5.2f} ms ({frames[0].format.name})")
f = arrs[10] if arrs[10].shape == (H*3//2, W) else av.VideoFrame.from_ndarray(arrs[10], format="yuv420p").reformat(format="nv12").to_ndarray()
t("transform mirror", lambda: nv12_transform(f, W, H, True, False, 0))
t("transform rotate 90", lambda: nv12_transform(f, W, H, False, False, 90))
lut = Nv12Lut(parse_cube(warm_cube(33))).tables(1.0); t("LUT table", lambda: lut.apply(f, W, H))
for k in ("portra400", "cinestill800t", "dreamy"):
    lp = looks.LookProcessor(looks.LOOKS_BY_KEY[k], 1.0, seed=0); t(f"look {k}", lambda: lp.apply(f, W, H))
eff = bake(Adjustments(exposure=.3, grade_shadows_sat=30, mix_red_hue=20)); t("effects table", lambda: eff.apply(f, W, H))
from phonecam.colour import ColourBaker, ColourState
state = ColourState(cube=parse_cube(warm_cube(33)), cube_id="warm", look=looks.LOOKS_BY_KEY["dreamy"],
                    adj=Adjustments(exposure=.3, grade_shadows_sat=30, mix_red_hue=20))
s0 = time.perf_counter(); merged = ColourBaker().bake(state)
print(f"{'merged colour bake (LUT+look+effects)':34s} {(time.perf_counter()-s0)*1e3:6.0f} ms")
t("merged colour table (one pass)", lambda: merged.apply(f, W, H))
fx = looks.LookProcessor(looks.LOOKS_BY_KEY["dreamy"], 1.0, seed=0, colour=False)
t("look optical effects only (dreamy)", lambda: fx.apply(f, W, H))
t("vcam: nv12->bgr24 (swscale)", lambda: av.VideoFrame.from_ndarray(f, format="nv12").reformat(format="bgr24").to_ndarray())
t("preview: nv12->rgb24 960x540", lambda: av.VideoFrame.from_ndarray(f, format="nv12").reformat(width=960, height=540, format="rgb24").to_ndarray())
# Quality 720p (card 02): one extra swscale resize, then everything after it runs on 1280x720
from phonecam.pipeline import nv12_zoom
w7, h7 = 1280, 720
f7 = t("720p: resize 1080p -> 720p", lambda: nv12_zoom(f, W, H, (0, 0, W, H), (w7, h7)))
fx7 = looks.LookProcessor(looks.LOOKS_BY_KEY["dreamy"], 1.0, seed=0, colour=False)
def chain(buf, w, h, lp): return lp.apply(merged.apply(buf, w, h), w, h)
t("chain 1080p: colour + dreamy fx (CPU)", lambda: chain(f, W, H, fx))
t("chain 720p: resize + colour + fx (CPU)", lambda: chain(nv12_zoom(f, W, H, (0, 0, W, H), (w7, h7)), w7, h7, fx7))
t("vcam 720p: nv12->bgr24", lambda: av.VideoFrame.from_ndarray(f7, format="nv12").reformat(format="bgr24").to_ndarray())

# GPU (gpu.py): needs a real OpenGL 3.3 context (not Qt's offscreen platform)
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
from PySide6.QtGui import QGuiApplication
from phonecam import gpu
_app = QGuiApplication.instance() or QGuiApplication([])
if not gpu.prepare():
    print("GPU: not available, GPU section skipped")
else:
    g = gpu.GpuEffects()
    mirrored = lambda: nv12_transform(f, W, H, True, False, 0)[0]
    t("GPU fx only (dreamy, up+readback)", lambda: g.apply(fx, f, W, H))
    t("GPU now: CPU colour only", lambda: merged.apply(f, W, H))
    t("GPU now: CPU colour + GPU dreamy", lambda: g.apply(fx, merged.apply(f, W, H), W, H))
    t("GPU now: mirror+colour+dreamy", lambda: g.apply(fx, merged.apply(mirrored(), W, H), W, H))
    t("GPU now: mirror+colour+dreamy+BGR", lambda: av.VideoFrame.from_ndarray(
        g.apply(fx, merged.apply(mirrored(), W, H), W, H), format="nv12").reformat(format="bgr24").to_ndarray())
    if hasattr(g, "process"):  # step 4b: transform + colour table + effects in one GPU job
        t("4b: colour only", lambda: g.process(f, W, H, tables=merged))
        t("4b: colour + dreamy", lambda: g.process(f, W, H, tables=merged, proc=fx))
        t("4b: mirror+colour+dreamy", lambda: g.process(f, W, H, mirror=True, tables=merged, proc=fx))
        t("4b: rotate90+colour+dreamy", lambda: g.process(f, W, H, rotate=90, tables=merged, proc=fx))
        t("4b: mirror+colour (no look)", lambda: g.process(f, W, H, mirror=True, tables=merged))
    g.close()

# ASCII (ascii_fx.py, §7 A): CPU stripes and the GPU passes, per 1080p frame (after the chain, its own up/readback)
from phonecam import ascii_fx
_ascii = {"Colour ASCII (cell colour, black)": dict(ascii=1, ascii_contrast=20),
          "Matrix (one colour, black)": dict(ascii=1, ascii_size=-2, ascii_colour=2, ascii_contrast=30),
          "Typewriter (one colour, paper)": dict(ascii=1, ascii_size=2, ascii_colour=1, ascii_background=2,
                                                 ascii_bg=0xF4F1E8, ascii_invert=1),
          "dimmed picture behind": dict(ascii=1, ascii_background=1)}
for name, kw in _ascii.items():
    r = ascii_fx.AsciiRenderer(ascii_fx.params(Adjustments(**kw)))
    t(f"ASCII CPU: {name}", lambda: r.apply(f, W, H))
    if gpu.ready():
        g = gpu.GpuEffects()
        t(f"ASCII GPU: {name}", lambda: r.apply_gpu(g, f, W, H))
        t(f"ASCII GPU after 4b colour+dreamy", lambda: r.apply_gpu(g, g.process(f, W, H, tables=merged, proc=fx)[0], W, H))
        g.close()
