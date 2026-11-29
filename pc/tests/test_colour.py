import numpy as np

from phonecam import colour, looks
from phonecam.colour import ColourBaker, ColourState
from phonecam.effects import Adjustments, bake, grade
from phonecam.lut import Nv12Lut, nv12_to_rgb, parse_cube, rgb_to_nv12
from tests.test_lut import cube_text

W, H = 256, 64
WARM = cube_text(5, lambda r, g, b: (min(1, r * 1.1), g, b * 0.85))
RED_TINT = cube_text(3, lambda r, g, b: (r, g * 0.5, b * 0.5))
ADJ = Adjustments(exposure=0.2, contrast=10, mix_red_hue=20, grade_shadows_hue=200, grade_shadows_sat=20)


def smooth_frame() -> np.ndarray:
    x = np.linspace(0.05, 0.95, W, dtype=np.float32)
    y = np.linspace(0.1, 0.9, H, dtype=np.float32)[:, None]
    rgb = np.stack([np.broadcast_to(x, (H, W)), np.broadcast_to(y, (H, W)),
                    np.broadcast_to(0.5 + 0.3 * (x - y), (H, W))], -1)
    return rgb_to_nv12(np.clip(rgb, 0, 1).astype(np.float32))


def test_nothing_on_is_no_pass():
    assert ColourBaker().bake(ColourState()) is None
    assert ColourBaker().bake(ColourState(cube=parse_cube(WARM), cube_id="w", lut_strength=0)) is None
    assert ColourBaker().bake(ColourState(look=looks.LOOKS_BY_KEY["bw"], look_strength=0)) is None


def test_one_table_matches_the_exact_chain_better_than_three_passes():
    cube, look = parse_cube(WARM), looks.LOOKS_BY_KEY["portra400"]
    frame = smooth_frame()
    # exact float reference, pixel by pixel: LUT (80 %) -> look colour (70 %) -> effects colour
    x = nv12_to_rgb(frame, W, H)
    x = x + 0.8 * (np.clip(cube.apply_rgb(x), 0, 1) - x)
    x = x + 0.7 * (np.clip(look.grade(x), 0, 1) - x)
    ref = rgb_to_nv12(grade(ADJ)(x)).astype(int)

    merged = ColourBaker().bake(ColourState(cube=cube, cube_id="w", lut_strength=0.8, look=look,
                                            look_strength=0.7, adj=ADJ)).apply(frame, W, H).astype(int)
    old_look = looks.LookProcessor(look, 0.7, seed=0)
    old_look._grain = old_look._chroma_grain = old_look._vignette = old_look._glow = 0  # colour only
    three = bake(ADJ).apply(old_look.apply(Nv12Lut(cube).tables(0.8).apply(frame, W, H), W, H), W, H).astype(int)

    err_merged, err_three = np.abs(merged - ref), np.abs(three - ref)
    assert np.percentile(err_merged, 99) <= 2 and err_merged.mean() < 1
    assert err_merged.mean() < err_three.mean()


def test_the_lut_comes_before_the_look():
    # a red-tinting LUT, then the black & white look: the result has no colour left
    state = ColourState(cube=parse_cube(RED_TINT), cube_id="red", look=looks.LOOKS_BY_KEY["bw"])
    out = ColourBaker().bake(state).apply(smooth_frame(), W, H)
    chroma = out[H:].astype(int) - 128
    assert np.abs(chroma).max() <= 2


def test_only_what_changed_is_recomputed(monkeypatch):
    calls = {"look": 0, "lut": 0}
    real_look = looks._GradeCube.apply_rgb

    def counting_look(self, rgb):
        calls["look"] += 1
        return real_look(self, rgb)

    monkeypatch.setattr(colour._GradeCube, "apply_rgb", counting_look)
    cube = parse_cube(WARM)
    real_lut = cube.apply_rgb
    object.__setattr__(cube, "apply_rgb", lambda rgb: (calls.__setitem__("lut", calls["lut"] + 1), real_lut(rgb))[1])
    look = looks.LOOKS_BY_KEY["portra400"]
    b = ColourBaker()
    base = dict(cube=cube, cube_id="w", look=look)

    b.bake(ColourState(**base, adj=ADJ))
    assert calls == {"look": 1, "lut": 1}
    b.bake(ColourState(**base, adj=ADJ.with_value("exposure", 0.5)))  # effects slider
    b.bake(ColourState(**base, look_strength=0.5, adj=ADJ))  # look strength: re-blend only
    assert calls == {"look": 1, "lut": 1}
    b.bake(ColourState(**base, lut_strength=0.5, adj=ADJ))  # LUT strength: the look sees new colours
    assert calls == {"look": 2, "lut": 1}
    b.bake(ColourState(**{**base, "look": looks.LOOKS_BY_KEY["dreamy"]}, lut_strength=0.5))
    assert calls == {"look": 3, "lut": 1}
    b.bake(ColourState(**{**base, "cube_id": "other"}))
    assert calls["lut"] == 2
