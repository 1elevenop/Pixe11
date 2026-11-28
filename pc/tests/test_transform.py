import numpy as np
import pytest

from phonecam.transform import nv12_transform


def make_nv12(w, h):
    y = np.arange(w * h, dtype=np.uint8).reshape(h, w)
    # UV plane: pairs (u, v) = (100+2k, 101+2k) so pair order is observable
    uv = (100 + np.arange(w * (h // 2))).astype(np.uint8).reshape(h // 2, w)
    return np.vstack([y, uv])


def planes(buf, w, h):
    return buf[:h], buf[h:].reshape(h // 2, w // 2, 2)


def test_mirror_4x2():
    src = make_nv12(4, 2)
    out, w, h = nv12_transform(src, 4, 2, True, False, 0)
    assert (w, h) == (4, 2)
    y, uv = planes(out, 4, 2)
    assert y.tolist() == [[3, 2, 1, 0], [7, 6, 5, 4]]
    # source UV row: (100,101),(102,103) -> pairs swapped, bytes within a pair intact
    assert uv.tolist() == [[[102, 103], [100, 101]]]


def test_flip_4x4():
    src = make_nv12(4, 4)
    out, w, h = nv12_transform(src, 4, 4, False, True, 0)
    y, uv = planes(out, 4, 4)
    assert y[0].tolist() == [12, 13, 14, 15]
    assert uv[0].tolist() == [[104, 105], [106, 107]]


def test_rotate90_swaps_dims():
    src = make_nv12(4, 2)
    out, w, h = nv12_transform(src, 4, 2, False, False, 90)
    assert (w, h) == (2, 4)
    assert out.shape == (6, 2)
    assert out.flags["C_CONTIGUOUS"]
    y, uv = planes(out, 2, 4)
    assert y[0, 1] == 0  # original top-left now top-right
    assert uv.shape == (2, 1, 2)
    assert uv[0, 0].tolist() == [100, 101]  # chroma pair stays together


def test_rotate270_is_inverse_of_90():
    src = make_nv12(4, 2)
    a, w, h = nv12_transform(src, 4, 2, False, False, 90)
    b, w2, h2 = nv12_transform(a, w, h, False, False, 270)
    assert (w2, h2) == (4, 2)
    assert np.array_equal(b, src)


def test_rotate180_equals_mirror_plus_flip():
    src = make_nv12(4, 4)
    a, _, _ = nv12_transform(src, 4, 4, False, False, 180)
    b, _, _ = nv12_transform(src, 4, 4, True, True, 0)
    assert np.array_equal(a, b)


def test_noop_returns_input_unchanged():
    src = make_nv12(4, 2)
    out, w, h = nv12_transform(src, 4, 2, False, False, 0)
    assert out is src and (w, h) == (4, 2)


def test_odd_dims_rejected():
    with pytest.raises(ValueError):
        nv12_transform(np.zeros((4, 3), np.uint8), 3, 2, True, False, 0)
