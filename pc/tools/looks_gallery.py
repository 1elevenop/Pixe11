"""Render every built-in look on test images, exactly as the app outputs them (NV12 in, the look's
colour table and optical effects, NV12 out), for visual review.

    uv run --with pillow python tools/looks_gallery.py OUT_DIR [IMAGE ...]

Writes OUT_DIR/NN-<look>.jpg (original vs look, per image, with a label) and OUT_DIR/overview.jpg
(every look on the first image). Without images it uses a few Windows wallpapers plus a generated
colour chart with skin-tone patches. Also prints the per-frame cost of each look at 1080p.
"""
import sys
import time
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from phonecam.looks import LOOKS, LookProcessor
from phonecam.lut import nv12_to_rgb, rgb_to_nv12

DEFAULT_IMAGES = [
    r"C:\Windows\Web\Wallpaper\Spotlight\img50.jpg",
    r"C:\Windows\Web\Wallpaper\ThemeC\img29.jpg",
    r"C:\Windows\Web\Screen\img102.jpg",
]
W, H = 1920, 1080

# ColorChecker Classic sRGB values (X-Rite, D50->D65 published averages), first row has skin.
CHECKER = [
    (115, 82, 68), (194, 150, 130), (98, 122, 157), (87, 108, 67), (133, 128, 177), (103, 189, 170),
    (214, 126, 44), (80, 91, 166), (193, 90, 99), (94, 60, 108), (157, 188, 64), (224, 163, 46),
    (56, 61, 150), (70, 148, 73), (175, 54, 60), (231, 199, 31), (187, 86, 149), (8, 133, 161),
    (243, 243, 242), (200, 200, 200), (160, 160, 160), (122, 122, 121), (85, 85, 85), (52, 52, 52),
]
SKIN = [(255, 224, 196), (241, 194, 160), (224, 172, 134), (198, 134, 96), (161, 102, 69), (110, 70, 46),
        (80, 52, 38)]


def chart() -> np.ndarray:
    img = np.zeros((H, W, 3), np.uint8)
    pw, ph = W // 6, (H * 5 // 8) // 4
    for i, c in enumerate(CHECKER):
        r, col = divmod(i, 6)
        img[r * ph:(r + 1) * ph, col * pw:(col + 1) * pw] = c
    y0 = 4 * ph
    sw = W // len(SKIN)
    for i, c in enumerate(SKIN):
        img[y0:y0 + H // 8, i * sw:(i + 1) * sw] = c
    y1 = y0 + H // 8
    ramp = np.linspace(0, 255, W).astype(np.uint8)
    img[y1:y1 + (H - y1) // 2] = ramp[None, :, None]
    hue = np.linspace(0, 360, W, endpoint=False)
    from colorsys import hsv_to_rgb
    sweep = np.array([hsv_to_rgb(h / 360, 0.85, 0.95) for h in hue]) * 255
    img[y1 + (H - y1) // 2:] = sweep.astype(np.uint8)[None]
    return img


def load(path: str) -> np.ndarray:
    with av.open(path) as c:
        frame = next(c.decode(video=0))
    # cover-crop to 16:9 1920x1080, like a camera frame
    scale = max(W / frame.width, H / frame.height)
    sw, sh = round(frame.width * scale), round(frame.height * scale)
    rgb = frame.reformat(width=sw, height=sh, format="rgb24").to_ndarray()
    x, y = (sw - W) // 2, (sh - H) // 2
    return np.ascontiguousarray(rgb[y:y + H, x:x + W])


def to_nv12(rgb: np.ndarray) -> np.ndarray:
    return rgb_to_nv12(rgb.astype(np.float32) / 255)


def to_rgb(nv12: np.ndarray) -> np.ndarray:
    return (nv12_to_rgb(nv12, W, H) * 255 + 0.5).astype(np.uint8)


def font(size: int):
    for name in ("segoeui.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def label(img: Image.Image, text: str) -> Image.Image:
    d = ImageDraw.Draw(img)
    f = font(28)
    box = d.textbbox((0, 0), text, font=f)
    d.rectangle((16, 16, 16 + box[2] - box[0] + 24, 16 + box[3] - box[1] + 20), fill=(0, 0, 0))
    d.text((28, 22), text, font=f, fill=(232, 229, 218))
    return img


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    paths = sys.argv[2:] or [p for p in DEFAULT_IMAGES if Path(p).exists()]
    sources = [(Path(p).stem, load(p)) for p in paths] + [("chart", chart())]
    nv12s = [(name, to_nv12(rgb), rgb) for name, rgb in sources]
    tw, th = W // 2, H // 2
    overview = []
    for i, look in enumerate(LOOKS, 1):
        t0 = time.perf_counter()
        proc = LookProcessor(look, 1.0, seed=7)
        bake = time.perf_counter() - t0
        times = []
        rows = []
        for name, nv12, rgb in nv12s:
            for _ in range(3):
                t = time.perf_counter()
                res = proc.apply(nv12, W, H)
                times.append(time.perf_counter() - t)
            after = Image.fromarray(to_rgb(res)).resize((tw, th), Image.LANCZOS)
            before = Image.fromarray(rgb).resize((tw, th), Image.LANCZOS)
            row = Image.new("RGB", (tw * 2, th))
            row.paste(label(before, "Original"), (0, 0))
            row.paste(label(after, look.name), (tw, 0))
            rows.append(row)
            if name == nv12s[0][0]:
                overview.append(label(Image.fromarray(to_rgb(res)).resize((W // 4, H // 4), Image.LANCZOS),
                                      look.name))
        sheet = Image.new("RGB", (tw * 2, th * len(rows)))
        for k, row in enumerate(rows):
            sheet.paste(row, (0, k * th))
        sheet.save(out / f"{i:02d}-{look.key}.jpg", quality=92)
        print(f"{look.name:24s} bake {bake * 1000:5.0f} ms   per 1080p frame median "
              f"{np.median(times) * 1000:5.1f} ms  max {max(times) * 1000:5.1f} ms")
    first = Image.fromarray(nv12s[0][2]).resize((W // 4, H // 4), Image.LANCZOS)
    tiles = [label(first, "Original")] + overview
    cols = 3
    grid = Image.new("RGB", (cols * W // 4, ((len(tiles) + cols - 1) // cols) * H // 4))
    for k, t in enumerate(tiles):
        grid.paste(t, ((k % cols) * W // 4, (k // cols) * H // 4))
    grid.save(out / "overview.jpg", quality=92)
    return 0


if __name__ == "__main__":
    sys.exit(main())
