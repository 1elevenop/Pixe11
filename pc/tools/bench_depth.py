"""Depth (depth.py) on this PC: the model's cost on the GPU (DirectML) and the CPU, the depth pass at 1080p,
and whether the video keeps its frame rate with Depth on (uv run python -m tools.bench_depth from pc/).

Needs the downloaded model (%LOCALAPPDATA%/Pixe11/models). Optional: --png DIR saves the test picture
through Depth view and Depth fog.
"""
import argparse
import os
import sys
import threading
import time
from pathlib import Path

import av
import numpy as np

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
from phonecam import depth, gpu  # noqa: E402
from phonecam.effects import Adjustments  # noqa: E402

W, H = 1920, 1080
ART = Path(__file__).resolve().parents[2] / "art" / "mascot" / "figure-plush.png"


def picture(w: int = W, h: int = H) -> np.ndarray:
    """The test picture fitted into a w x h NV12 frame (pillarboxed on a grey floor-to-wall gradient)."""
    img = next(av.open(str(ART)).decode(video=0)).to_ndarray(format="rgb24")
    ih, iw = img.shape[:2]
    s = h / ih
    fw = int(iw * s) // 2 * 2
    fit = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(width=fw, height=h).to_ndarray()
    canvas = np.empty((h, w, 3), np.uint8)
    canvas[:] = np.linspace(70, 170, h, dtype=np.float32)[:, None, None].astype(np.uint8)
    x0 = (w - fw) // 2
    canvas[:, x0:x0 + fw] = fit
    return av.VideoFrame.from_ndarray(canvas, format="rgb24").reformat(
        format="nv12", dst_colorspace="ITU709", dst_color_range="MPEG").to_ndarray()


def timed(fn, n: int) -> float:
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t) / n * 1000


def bench_model(frame: np.ndarray, prefer_gpu: bool) -> None:
    b = depth.OnnxBackend(depth.model_path(), prefer_gpu=prefer_gpu)
    mw, mh = depth.model_size(W, H, b.long_side)

    def scale():
        f = av.VideoFrame.from_ndarray(frame, format="nv12")
        return f.reformat(width=mw, height=mh, format="rgb24", interpolation="AREA",
                          src_colorspace="ITU709", src_color_range="MPEG").to_ndarray()

    rgb = scale()
    t0 = time.perf_counter()
    b.run(rgb)
    first = (time.perf_counter() - t0) * 1000
    n = 40 if b.gpu else 15
    ms_scale = timed(scale, n)
    ms_run = timed(lambda: b.run(rgb), n)
    sm = depth.DepthSmoother()
    raw = b.run(rgb)
    ms_smooth = timed(lambda: sm.update(raw), n)
    print(f"model on the {b.provider} at {mw}x{mh}: first run (session) {first:.0f} ms; "
          f"scale {ms_scale:.2f} + inference {ms_run:.2f} + smoothing {ms_smooth:.2f} = "
          f"{ms_scale + ms_run + ms_smooth:.2f} ms")


def bench_effect(frame: np.ndarray) -> None:
    mx, my = np.meshgrid(np.linspace(0, 1, 364), np.linspace(0, 1, 210))
    dmap = (255 * my).astype(np.uint8)
    t = depth.effect_tables(Adjustments(depth=1, depth_mode=1))
    print(f"depth pass 1080p, CPU: {timed(lambda: depth.apply(frame, W, H, dmap, t), 20):.2f} ms")
    if not gpu.available():
        print("depth pass 1080p, GPU: no OpenGL 3.3")
        return
    out = {}

    def work():
        g = gpu.GpuEffects()
        g.depth(frame, W, H, dmap, t)
        out["new map each frame"] = timed(lambda: g.depth(frame, W, H, dmap.copy(), t), 60)
        out["same map"] = timed(lambda: g.depth(frame, W, H, dmap, t), 60)
        g.close()

    th = threading.Thread(target=work)
    th.start()
    th.join()
    print("depth pass 1080p, GPU (upload + 2 passes + readback): "
          + ", ".join(f"{k} {v:.2f} ms" for k, v in out.items()))


def bench_video(frame: np.ndarray, prefer_gpu: bool | None, seconds: float = 6.0) -> None:
    """Run the pipeline's output chain at 30 fps on a worker thread, as the source thread does."""
    from phonecam.pipeline import Pipeline

    class NoCam:
        device = ""

        def send(self, *a):
            pass

        def close(self):
            pass

    class NoAudio:
        mic = error = ""

        def start(self):
            return True

        def stop(self):
            pass

    pl = Pipeline(vcam=NoCam(), audio=NoAudio())
    est = None
    if prefer_gpu is not None:
        est = depth.DepthEstimator(lambda: depth.OnnxBackend(depth.model_path(), prefer_gpu=prefer_gpu))
        est.start()
        while not est.ready and not est.error:
            time.sleep(0.05)
        pl.set_depth(est, depth.effect_tables(Adjustments(depth=1, depth_mode=1)))
    vf = av.VideoFrame.from_ndarray(frame, format="nv12")
    res = {}

    def work():
        pl._transformed(vf)  # warm: GL context, the model's first session
        if est is not None:
            while est.latest() is None and not est.error:
                pl._transformed(vf)
                time.sleep(0.01)
        seq0 = est.latest().seq if est is not None else 0
        times, start, next_at = [], time.perf_counter(), time.perf_counter()
        while time.perf_counter() - start < seconds:
            t0 = time.perf_counter()
            pl._transformed(vf)
            times.append((time.perf_counter() - t0) * 1000)
            next_at += 1 / 30
            time.sleep(max(0.0, next_at - time.perf_counter()))
        el = time.perf_counter() - start
        res.update(fps=len(times) / el, mean=float(np.mean(times)), p95=float(np.percentile(times, 95)),
                   maps=((est.latest().seq - seq0) / el) if est is not None else 0.0, used=pl._depth_shown)
        pl._gpu_release()

    th = threading.Thread(target=work)
    th.start()
    th.join()
    if est is not None:
        est.stop()
    label = "Depth off" if prefer_gpu is None else f"Depth fog, model on the {'GPU' if prefer_gpu else 'CPU'}"
    print(f"video at 30 fps, {label:30s}: {res['fps']:.1f} fps, frame {res['mean']:.2f} ms "
          f"(p95 {res['p95']:.2f}), depth maps {res['maps']:.1f}/s {res['used']}")


def save_pngs(frame: np.ndarray, folder: Path) -> None:
    from PySide6.QtGui import QImage

    folder.mkdir(parents=True, exist_ok=True)
    b = depth.OnnxBackend(depth.model_path())
    mw, mh = depth.model_size(W, H, b.long_side)
    rgb = av.VideoFrame.from_ndarray(frame, format="nv12").reformat(
        width=mw, height=mh, format="rgb24", interpolation="AREA",
        src_colorspace="ITU709", src_color_range="MPEG").to_ndarray()
    dmap = depth.DepthSmoother().update(b.run(rgb))
    shots = {"original": None, "view-rainbow": Adjustments(depth=1),
             "view-ironbow-blend40": Adjustments(depth=1, depth_palette=1, depth_blend=40),
             "fog-white": Adjustments(depth=1, depth_mode=1),
             "fog-black-near": Adjustments(depth=1, depth_mode=1, depth_fog_colour=2, depth_distance=-60),
             "fog-blue-haze": Adjustments(depth=1, depth_mode=1, depth_fog_colour=3, depth_fog=40)}
    for name, adj in shots.items():
        out = frame if adj is None else depth.apply(frame, W, H, dmap, depth.effect_tables(adj))
        rgb = np.ascontiguousarray(av.VideoFrame.from_ndarray(out, format="nv12").reformat(
            width=960, height=540, format="rgb24", src_colorspace="ITU709", src_color_range="MPEG").to_ndarray())
        QImage(rgb.data, 960, 540, 960 * 3, QImage.Format.Format_RGB888).save(str(folder / f"depth-{name}.png"))
    print(f"PNGs ({b.provider}, map {mw}x{mh}) in {folder}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--png", type=Path, help="save the test picture through the depth effects here")
    args = ap.parse_args()
    if not depth.model_ready():
        sys.exit(f"no model at {depth.model_path()}: switch Depth on in the app once to download it")
    from PySide6.QtGui import QGuiApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    app = QGuiApplication([])  # noqa: F841  (gpu.prepare needs it)
    gpu.prepare()
    frame = picture()
    if args.png:
        save_pngs(frame, args.png)
    for prefer_gpu in (True, False):
        bench_model(frame, prefer_gpu)
    bench_effect(frame)
    for prefer_gpu in (None, True, False):
        bench_video(frame, prefer_gpu)


if __name__ == "__main__":
    main()
