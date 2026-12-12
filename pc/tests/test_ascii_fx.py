"""ASCII effect (ascii_fx.py): the CPU path against a slow per-pixel reference of the documented maths.
The GPU path is checked against the CPU in test_gpu.py."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from phonecam import ascii_fx  # noqa: E402
from phonecam.effects import Adjustments  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


def _frame(w, h, seed=0):
    rng = np.random.default_rng(seed)
    y = np.clip(np.linspace(0, 255, w)[None, :] + rng.normal(0, 30, (h, w)), 0, 255)
    uv = rng.integers(60, 200, (h // 2, w), dtype=np.uint8)
    return np.vstack([y.astype(np.uint8), uv])


def _reference(r: ascii_fx.AsciiRenderer, frame, w, h):
    """Every pixel on its own, straight from the module docstring."""
    cw, ch = r.cw, r.ch
    out = np.empty_like(frame)
    Y, UV = frame[:h].astype(int), frame[h:].astype(int)
    for cy in range(0, h, ch):
        for cx in range(0, w, cw):
            cell_y = Y[cy:cy + ch, cx:cx + cw]
            cell_uv = UV[cy // 2:(cy + ch) // 2, cx:cx + cw]
            my = int(cell_y.sum()) // cell_y.size
            mu, mv = int(cell_uv[:, 0::2].sum()) // (cell_uv.size // 2), int(cell_uv[:, 1::2].sum()) // (cell_uv.size // 2)
            glyph = r.atlas[r.idx_lut[my]].astype(int)
            fg = (int(r.fg_lut[my]), mu, mv) if r.fg is None else r.fg
            for y in range(cy, min(h, cy + ch)):
                for x in range(cx, min(w, cx + cw)):
                    a = glyph[y - cy, x - cx]
                    bg = (Y[y, x] * ascii_fx.DIM + 16 * (256 - ascii_fx.DIM)) >> 8 if r.bg is None else r.bg[0]
                    out[y, x] = (bg * (255 - a) + fg[0] * a + 127) // 255
            for qy in range(cy // 2, min(h, cy + ch) // 2):
                for qx in range(cx // 2, min(w, cx + cw) // 2):
                    ly, lx = 2 * qy - cy, 2 * qx - cx
                    a = (glyph[ly, lx] + glyph[ly, lx + 1] + glyph[ly + 1, lx] + glyph[ly + 1, lx + 1] + 2) >> 2
                    for k in (0, 1):
                        src = UV[qy, 2 * qx + k]
                        bg = (src * ascii_fx.DIM + 128 * (256 - ascii_fx.DIM)) >> 8 if r.bg is None else r.bg[1 + k]
                        out[h + qy, 2 * qx + k] = (bg * (255 - a) + fg[1 + k] * a + 127) // 255
    return out


CASES = {
    "original_black": dict(ascii=1),
    "one_custom_bg": dict(ascii=1, ascii_colour=1, ascii_fg=ascii_fx.fg_value(0x102030), ascii_background=2,
                          ascii_bg=0xF4F1E8, ascii_invert=1),
    "green_dimmed": dict(ascii=1, ascii_colour=2, ascii_background=1, ascii_chars=1, ascii_contrast=60),
    "original_dimmed": dict(ascii=1, ascii_background=1, ascii_size=-4, ascii_chars=2),
}


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("size", [(64, 48), (70, 38)])  # whole cells, and cells cut by the right/bottom edge
def test_cpu_matches_reference(name, size):
    w, h = size
    r = ascii_fx.AsciiRenderer(ascii_fx.params(Adjustments(**CASES[name])))
    f = _frame(w, h)
    assert (r.apply(f, w, h) == _reference(r, f, w, h)).all()


def test_long_custom_ramp_uses_the_per_pixel_path_and_matches():
    w, h = 96, 64
    adj = Adjustments(ascii=1, ascii_chars=ascii_fx.CUSTOM, ascii_size=24)
    r = ascii_fx.AsciiRenderer(ascii_fx.params(adj, "abcdefghijklmnopqrstuvwxyz012345"))
    assert r._mode == "pixel" and r.n == 32
    f = _frame(w, h, 3)
    assert (r.apply(f, w, h) == _reference(r, f, w, h)).all()


def test_threaded_stripes_give_the_same_bytes():
    w, h = 1280, 720
    for kw in CASES.values():
        r = ascii_fx.AsciiRenderer(ascii_fx.params(Adjustments(**kw)))
        f = _frame(w, h, 1)
        assert (r.apply(f, w, h, threads=1) == r.apply(f, w, h, threads=4)).all()


def test_blend_is_exact_division():
    a = np.arange(256)[:, None, None]
    bg = np.arange(256)[None, :, None]
    fg = np.array([0, 1, 127, 254, 255])[None, None, :]
    assert (ascii_fx.blend(bg, fg, a) == (bg * (255 - a) + fg * a + 127) // 255).all()


def test_dark_cells_get_sparse_characters_unless_inverted():
    lut = ascii_fx.index_lut(10)
    assert lut[16] == 0 and lut[235] == 9 and (np.diff(lut.astype(int)) >= 0).all()
    inv = ascii_fx.index_lut(10, invert=True)
    assert inv[16] == 9 and inv[235] == 0
    boosted = ascii_fx.index_lut(10, contrast=100)
    assert boosted[80] < lut[80] and boosted[170] > lut[170]  # pushed away from mid grey


def test_settings_from_adjustments():
    assert ascii_fx.params(Adjustments()) is None  # off
    p = ascii_fx.params(Adjustments(ascii=1))
    assert (p.cell, p.chars, p.colour, p.background) == (8, ascii_fx.CLASSIC, ascii_fx.ORIGINAL, ascii_fx.BLACK)
    assert ascii_fx.params(Adjustments(ascii=1, ascii_size=24)).cell == 32
    assert ascii_fx.params(Adjustments(ascii=1, ascii_size=-4)).cell == 4
    assert ascii_fx.params(Adjustments(ascii=1, ascii_colour=1)).fg == 0xFFFFFF  # one colour defaults to white
    assert ascii_fx.params(Adjustments(ascii=1, ascii_colour=3), accent="#2F5BFF").fg == 0x2F5BFF
    assert ascii_fx.params(Adjustments(ascii=1, ascii_chars=3), "  ab").chars == "  ab"
    assert ascii_fx.params(Adjustments(ascii=1, ascii_chars=3), "").chars == ascii_fx.CLASSIC  # empty custom
    assert len(ascii_fx.ramp(3, "x" * 100)) == ascii_fx.MAX_TEXT
    assert ascii_fx.fg_rgb(ascii_fx.fg_value(0x123456)) == 0x123456


def test_atlas_has_ink_where_expected():
    atlas = ascii_fx.render_atlas(" .@█░", 8, 16)
    ink = atlas.reshape(5, -1).mean(axis=1)
    assert ink[0] == 0 and 0 < ink[1] < ink[2] < ink[3] == 255  # space, dot, @, full block
    assert ink[4] == 255 / 4  # light shade: a quarter of the pixels


def test_odd_frames_pass_through():
    r = ascii_fx.AsciiRenderer(ascii_fx.params(Adjustments(ascii=1)))
    f = np.zeros((9, 7), np.uint8)
    assert r.apply(f, 7, 6) is f
