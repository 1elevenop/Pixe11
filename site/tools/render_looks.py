"""Render the website's demo picture through the real Pixe11 film looks.

    cd pc
    uv run --with pillow python ../site/tools/render_looks.py

Writes site/public/img/look-<key>.webp with thumbnails, and the link-card picture card.jpg.
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pc"), str(ROOT / "pc" / "tools")]

from looks_gallery import H, W, load, to_nv12, to_rgb  # noqa: E402
from phonecam.looks import LOOKS, LookProcessor  # noqa: E402

OUT = ROOT / "site" / "public" / "img"
SCENE = ROOT / "logo-dna" / "pixe11" / "Assets" / "Cobalt Pixel Toy in a Cozy Studio.png"


def save(rgb: np.ndarray, name: str) -> None:
    img = Image.fromarray(rgb)
    img.resize((1600, 900), Image.LANCZOS).save(OUT / f"{name}.webp", quality=82, method=6)
    img.resize((240, 135), Image.LANCZOS).save(OUT / f"{name}-thumb.webp", quality=78, method=6)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rgb = load(str(SCENE))
    save(rgb, "look-original")
    Image.fromarray(rgb).crop((0, 36, W, 36 + 1008)).resize((1200, 630), Image.LANCZOS).save(
        OUT / "card.jpg", quality=86)
    nv12 = to_nv12(rgb)
    for look in LOOKS:
        save(to_rgb(LookProcessor(look, 1.0, seed=7).apply(nv12, W, H)), f"look-{look.key}")


if __name__ == "__main__":
    main()
