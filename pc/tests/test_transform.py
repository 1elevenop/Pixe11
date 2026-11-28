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


# -- auto-rotate: phone rotation combined with the user's transform ----------

from phonecam.transform import effective_transform, status_rotation  # noqa: E402


@pytest.mark.parametrize("status,expected", [
    ({}, 0),                      # old phone: no key
    ({"rotation": 0}, 0),
    ({"rotation": 90}, 90),
    ({"rotation": 180}, 180),
    ({"rotation": 270}, 270),
    ({"rotation": 45}, 0),        # not a quadrant
    ({"rotation": "90"}, 0),
    ({"rotation": None}, 0),
    ({"rotation": True}, 0),
])
def test_status_rotation(status, expected):
    assert status_rotation(status) == expected


@pytest.mark.parametrize("manual", [0, 90, 180, 270])
@pytest.mark.parametrize("phone", [0, 90, 180, 270])
def test_auto_rotate_adds_phone_rotation_to_manual(manual, phone):
    assert effective_transform(False, False, manual, phone, True) == (False, False, (manual + phone) % 360)
    assert effective_transform(False, False, manual, phone, False) == (False, False, manual)


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("manual", [0, 90, 180, 270])
@pytest.mark.parametrize("phone", [0, 90, 180, 270])
def test_effective_transform_is_upright_then_user_transform(mirror, flip, manual, phone):
    """Output = the user's mirror/flip/rotate applied to the image the phone rotation made upright,
    so "Mirror" still mirrors left-right when the phone is held portrait."""
    w, h = 8, 4
    src = make_nv12(w, h)
    upright, uw, uh = nv12_transform(src, w, h, False, False, phone)
    want, ww, wh = nv12_transform(upright, uw, uh, mirror, flip, manual)
    got, gw, gh = nv12_transform(src, w, h, *effective_transform(mirror, flip, manual, phone, True))
    assert (gw, gh) == (ww, wh)
    assert np.array_equal(got, want)
