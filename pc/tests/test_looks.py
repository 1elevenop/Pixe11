import colorsys
import os
import time

import numpy as np
import pytest

from phonecam.looks import LOOKS, LOOKS_BY_KEY, Effects, Look, LookProcessor, monotone_curve
from phonecam.lut import nv12_to_rgb, rgb_to_nv12

W, H = 640, 360
NAMES = ["Kodak Gold 200", "Kodak Portra 400", "Fuji Superia 400", "Polaroid Vintage", "90s Disposable Camera",
         "Y2K Digicam", "CineStill 800T", "Black & White Film", "Instax Pastel", "Faded 90s Film",
         "Dreamy Soft Focus"]
SKIN = np.array([[255, 224, 196], [241, 194, 160], [224, 172, 134], [198, 134, 96], [161, 102, 69],
                 [110, 70, 46]], np.float32) / 255


def flat(rgb, w=W, h=H):
    img = np.empty((h, w, 3), np.float32)
    img[:] = rgb
    return rgb_to_nv12(img)


def test_all_eleven_looks_in_order():
    assert [lk.name for lk in LOOKS] == NAMES
    assert len(LOOKS_BY_KEY) == 11


@pytest.mark.parametrize("look", LOOKS, ids=lambda lk: lk.key)
def test_zero_strength_is_a_clean_pass_through(look):
    # smooth content: per-pixel random colours are not representable in NV12 (shared chroma)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    rgb = np.stack([0.15 + 0.7 * xx / W, 0.15 + 0.7 * yy / H, 0.5 + 0.3 * np.sin(xx / 40)], -1)
    frame = rgb_to_nv12(rgb.astype(np.float32))
    out = LookProcessor(look, 0.0, seed=1).apply(frame, W, H)
    assert np.abs(out.astype(int) - frame.astype(int)).max() <= 3  # NV12 table round trip only


@pytest.mark.parametrize("look", LOOKS, ids=lambda lk: lk.key)
def test_input_frame_is_not_modified(look):
    frame = flat((0.5, 0.4, 0.3))
    before = frame.copy()
    LookProcessor(look, 1.0, seed=1).apply(frame, W, H)
    assert np.array_equal(frame, before)


@pytest.mark.parametrize("look", [lk for lk in LOOKS if lk.key != "bw"], ids=lambda lk: lk.key)
def test_skin_keeps_a_natural_hue(look):
    out = look.grade(SKIN.copy())
    for before, after in zip(SKIN, out):
        h = colorsys.rgb_to_hsv(*after)[0] * 360
        assert 12 <= h <= 45, f"{look.name}: skin {np.round(before * 255)} -> hue {h:.0f}"


@pytest.mark.parametrize("look", LOOKS, ids=lambda lk: lk.key)
def test_grey_ramp_never_inverts(look):
    ramp = np.repeat(np.linspace(0, 1, 256, dtype=np.float32)[:, None], 3, axis=1)
    out = look.grade(ramp)
    y = out @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    assert np.all(np.diff(y) >= -1e-4), look.name
    assert out.min() >= 0 and out.max() <= 1


def test_black_and_white_has_no_colour():
    rng = np.random.default_rng(2)
    frame = rgb_to_nv12(rng.uniform(0, 1, (H, W, 3)).astype(np.float32))
    out = LookProcessor(LOOKS_BY_KEY["bw"], 1.0, seed=1).apply(frame, W, H)
    assert np.abs(out[H:].astype(int) - 128).max() <= 1


def test_grain_moves_between_frames_without_shifting_brightness():
    proc = LookProcessor(LOOKS_BY_KEY["disposable"], 1.0, seed=3)
    frame = flat((0.5, 0.5, 0.5))
    a, b = proc.apply(frame, W, H), proc.apply(frame, W, H)
    centre = (slice(H // 4, 3 * H // 4), slice(W // 4, 3 * W // 4))  # away from the vignette
    assert not np.array_equal(a[centre], b[centre])
    clean = LookProcessor(Look("t", "t", LOOKS_BY_KEY["disposable"].grade), 1.0).apply(frame, W, H)
    assert abs(a[centre].mean() - clean[centre].mean()) < 1.0
    assert a[centre].astype(float).std() > 2.0


def test_vignette_darkens_the_corners():
    frame = flat((0.6, 0.6, 0.6))
    look = Look("v", "v", lambda rgb: rgb, Effects(vignette=0.4))
    out = LookProcessor(look, 1.0).apply(frame, W, H)
    assert out[:8, :8].mean() < out[H // 2 - 4:H // 2 + 4, W // 2 - 4:W // 2 + 4].mean() - 30


def bright_spot():
    rgb = np.full((H, W, 3), 0.08, np.float32)
    yy, xx = np.mgrid[0:H, 0:W]
    rgb[(xx - W // 2) ** 2 + (yy - H // 2) ** 2 < 20 ** 2] = 1.0
    return rgb_to_nv12(rgb)


def test_cinestill_halation_is_a_red_glow_around_highlights():
    frame = bright_spot()
    with_h = LookProcessor(LOOKS_BY_KEY["cinestill800t"], 1.0, seed=1)
    look = LOOKS_BY_KEY["cinestill800t"]
    no_h = LookProcessor(Look("n", "n", look.grade, Effects()), 1.0)
    a, b = with_h.apply(frame, W, H), no_h.apply(frame, W, H)
    v = H + H // 4  # chroma row through the spot's centre (NV12: V is the odd byte)
    ring = slice(W // 2 + 22, W // 2 + 30)  # 2-10 px outside the spot (bytes = pixels in NV12)
    va = a[v, ring][1::2].astype(int).mean()
    vb = b[v, ring][1::2].astype(int).mean()
    assert va > vb + 4  # redder around the highlight


def test_dreamy_glow_brightens_near_light():
    frame = bright_spot()
    look = LOOKS_BY_KEY["dreamy"]
    a = LookProcessor(look, 1.0, seed=1).apply(frame, W, H)
    b = LookProcessor(Look("n", "n", look.grade, Effects()), 1.0).apply(frame, W, H)
    near = (slice(H // 2 - 4, H // 2 + 4), slice(W // 2 + 30, W // 2 + 40))
    assert a[near].mean() > b[near].mean() + 8


def test_monotone_curve_hits_its_points_and_stays_monotone():
    c = monotone_curve([(0, 0.05), (0.3, 0.2), (0.7, 0.85), (1, 0.95)])
    x = np.linspace(0, 1, 1001, dtype=np.float32)
    y = c(x)
    assert np.all(np.diff(y) >= -1e-6)
    assert abs(c(np.float32([0.3]))[0] - 0.2) < 2e-3 and abs(c(np.float32([1.0]))[0] - 0.95) < 1e-3


def test_strength_scales_between_original_and_full_look():
    frame = flat((0.55, 0.5, 0.45))
    look = Look("g", "g", LOOKS_BY_KEY["gold200"].grade)  # colour only
    full = LookProcessor(look, 1.0).apply(frame, W, H).astype(int)
    half = LookProcessor(look, 0.5).apply(frame, W, H).astype(int)
    none = LookProcessor(look, 0.0).apply(frame, W, H).astype(int)
    assert np.all(np.abs(half - (full + none) / 2) <= 1.5)


# 30 ms on the dev PC; GitHub's shared 4-core runners are ~10% slower and noisy, so there the budget only
# catches a real (2x) slowdown.
FRAME_BUDGET_S = 0.060 if os.environ.get("CI") == "true" else 0.030


@pytest.mark.parametrize("look", LOOKS, ids=lambda lk: lk.key)
def test_1080p_holds_30_fps(look):
    w, h = 1920, 1080
    rng = np.random.default_rng(4)
    frame = rgb_to_nv12(rng.uniform(0, 1, (h // 8, w // 8, 3)).astype(np.float32).repeat(8, 0).repeat(8, 1))
    proc = LookProcessor(look, 1.0, seed=1)
    proc.apply(frame, w, h)  # warm-up: caches
    times = []
    for _ in range(5):
        t = time.perf_counter()
        proc.apply(frame, w, h)
        times.append(time.perf_counter() - t)
    assert np.median(times) < FRAME_BUDGET_S, f"{look.name}: {np.median(times) * 1000:.1f} ms"


def test_rgb_round_trip_helper_is_sane():
    frame = flat((0.25, 0.5, 0.75))
    back = nv12_to_rgb(frame, W, H)[H // 2, W // 2]
    assert np.allclose(back, (0.25, 0.5, 0.75), atol=0.02)
