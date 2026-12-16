"""The 1080p output chain with a look and overlays, end to end (uv run python -m tools.bench_overlays from pc/).

Runs Pipeline._transformed on a 1080p frame at 60 calls a second for a few seconds per case: no overlays, three
layers on top (a logo, a GIF, a full-frame 1080p video at 50%), and the same with the logo under the effects
(which leaves the one-pass GPU chain). Prints the mean, p95 and worst time per frame and the share over the
16.7 ms a 60 fps frame has. GPU when there is one (a real OpenGL context), then the CPU.
"""
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests")]
import av
import numpy as np
from PySide6.QtGui import QGuiApplication

from phonecam import gpu, looks
from phonecam.colour import ColourBaker, ColourState
from phonecam.effects import Adjustments
from phonecam.overlay import Layer, OverlayStack
from phonecam.pipeline import Pipeline
from test_overlay import write_gif, write_png

W, H, SECONDS = 1920, 1080, 5


def media(folder: str) -> tuple[str, str, str]:
    logo = np.zeros((200, 400, 4), np.uint8)
    logo[20:180, 20:380] = (255, 255, 255, 255)
    png = write_png(os.path.join(folder, "logo.png"), logo)
    gif = write_gif(os.path.join(folder, "sticker.gif"), [(255, 0, 0), (0, 0, 255)] * 10, size=(240, 240))
    vid = os.path.join(folder, "clip.mp4")
    with av.open(vid, "w") as c:
        s = c.add_stream("libx264", rate=30)
        s.width, s.height, s.pix_fmt = W, H, "yuv420p"
        for i in range(150):
            img = np.zeros((H, W, 3), np.uint8)
            img[:, (i * 12) % W:] = (0, 160, 220)
            for p in s.encode(av.VideoFrame.from_ndarray(img, format="rgb24")):
                c.mux(p)
        for p in s.encode():
            c.mux(p)
    return png, gif, vid


def run(p: Pipeline, frame: av.VideoFrame, label: str) -> None:
    out: dict = {}

    def work() -> None:  # a worker thread, as in the app (GL contexts are per thread)
        p._transformed(frame)
        time.sleep(0.5)  # players start, looks warm up
        times, end, nxt = [], time.monotonic() + SECONDS, time.monotonic()
        while time.monotonic() < end:
            t = time.perf_counter()
            p._transformed(frame)
            times.append((time.perf_counter() - t) * 1000)
            nxt += 1 / 60
            time.sleep(max(0.0, nxt - time.monotonic()))
        out["t"] = np.array(times)
        out["gpu"] = p._gpu_used
        p._gpu_release()

    th = threading.Thread(target=work)
    th.start()
    th.join()
    a = out["t"]
    print(f"{label:44s} {'GPU' if out['gpu'] else 'CPU'}  mean {a.mean():5.1f} ms  p95 {np.percentile(a, 95):5.1f}"
          f"  max {a.max():5.1f}  over 16.7 ms {(a > 16.7).mean() * 100:4.1f}%")


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 (keeps Qt alive for the GPU)
    has_gpu = gpu.prepare()
    folder = tempfile.mkdtemp()
    png, gif, vid = media(folder)
    rng = np.random.default_rng(0)
    img = (rng.integers(0, 255, (H, W, 3), np.uint8) // 4 + 100).astype(np.uint8)
    frame = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="nv12")
    look = looks.LOOKS_BY_KEY["portra400"]
    colour = ColourBaker().bake(ColourState(look=look, adj=Adjustments(exposure=.3)))
    top = [Layer(png, size=20), Layer(gif, anchor=0, size=15), Layer(vid, anchor=4, size=100, opacity=50)]
    under = [Layer(png, size=20, under=True)] + top[1:]
    for use_gpu in ([True, False] if has_gpu else [False]):
        gpu._enabled = use_gpu
        Pipeline.FADE_S = 0
        p = Pipeline()
        p.set_colour(colour)
        p.set_look(looks.LookProcessor(look, 1.0, seed=0, colour=False))
        p.set_transform(True, False, 0)  # Mirror, as most calls use
        stack = OverlayStack()
        p.set_overlays(stack)
        for label, layers in (("Portra 400 + mirror, no overlays", []),
                              ("+ logo, GIF, 1080p video 50% on top", top),
                              ("+ the same, the logo under the effects", under)):
            stack.set_layers(layers)
            run(p, frame, label)
        stack.close()
    if not has_gpu:
        print("GPU: not available (CPU only)")


if __name__ == "__main__":
    main()
