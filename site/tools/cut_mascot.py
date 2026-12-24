"""Cut the One Pixel mascot out of its green background for the website.

    uv run --no-project --with pillow --with numpy python site/tools/cut_mascot.py

Reads logo-dna/pixe11/Assets (the original pictures, kept on the owner's PC, not in git), writes site/public/img/mascot-<name>.webp, and the apps' figure in art/mascot/one-pixel. Each GIF becomes an animated WebP that
plays twice, plus a still of its first frame for visitors who ask for less motion.
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageSequence

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "logo-dna" / "pixe11" / "Assets"
OUT = ROOT / "site" / "public" / "img"
ART = ROOT / "art" / "mascot" / "one-pixel"
STILLS = {"laptop": ("Cobalt Mascot Carries an Open Laptop.png", 520),
          "call": ("Cobalt Mascot Greets from Silver Laptop.png", 520),
          "cable": ("Cobalt mascot grips a taut cable.png", 1000)}
MOVING = {"phone": "Cobalt toy mascot with flashing smartphone.gif", "pair": "Cobalt mascot sends a blue signal.gif",
          "wave": "Cobalt Mascot*Friendly Green-Screen Wave.gif", "asleep": "Sleeping Cobalt Blue Pixel Mascot.gif"}


def cut(img: Image.Image) -> Image.Image:
    c = np.asarray(img.convert("RGB"), np.float32)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    other = np.maximum(r, b)
    a = 1 - np.clip((g - other - 12) / 205, 0, 1)
    a = np.clip((a - .06) / .88, 0, 1)
    safe = np.maximum(a, .05)
    g = np.minimum((g - (1 - a) * 255) / safe, other / safe)  # take the green light out of the soft edge
    rgb = np.stack([r / safe, g, b / safe], -1).clip(0, 255)
    return Image.fromarray(np.dstack([rgb, a * 255]).astype(np.uint8), "RGBA")


def square(frames: list[Image.Image], size: int) -> list[Image.Image]:
    """One square crop around everything the frames show, standing on the bottom edge."""
    boxes = np.array([f.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox() for f in frames])
    x0, y0, x1, y1 = boxes[:, 0].min(), boxes[:, 1].min(), boxes[:, 2].max(), boxes[:, 3].max()
    side = max(x1 - x0, y1 - y0) + 4
    left, top = (x0 + x1 - side) // 2, y1 + 2 - side
    size = min(size, side)
    return [f.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS) for f in frames]


def main() -> None:
    figure = cut(Image.open(SRC / "Blue Pixel Mascot on Green Screen.png"))
    figure.crop(figure.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()).save(ART / "figure.png", optimize=True)
    for name, (file, size) in STILLS.items():
        square([cut(Image.open(SRC / file))], size)[0].save(OUT / f"mascot-{name}.webp", quality=86, method=6)
    for name, pattern in MOVING.items():
        gif = Image.open(next(SRC.glob(pattern)))
        shown = [(f.convert("RGB"), f.info["duration"]) for f in ImageSequence.Iterator(gif)]
        frames = square([cut(f) for f, _ in shown], 520)
        frames[0].save(OUT / f"mascot-{name}-still.webp", quality=86, method=6)
        frames[0].save(OUT / f"mascot-{name}.webp", save_all=True, append_images=frames[1:],
                       duration=[d for _, d in shown], loop=2, quality=80, method=4)


if __name__ == "__main__":
    main()
