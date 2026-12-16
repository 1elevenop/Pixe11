import numpy as np

from phonecam import peaking


def test_sharp_edges_are_marked_and_soft_ones_are_not():
    img = np.zeros((40, 80, 3), np.uint8)
    img[:, 20:] = 200  # a hard edge at x = 20
    img[:, 40:] = np.linspace(200, 0, 40, dtype=np.uint8)[None, :, None]  # a soft ramp
    mask = peaking.edges(img)
    assert mask[:, 19:21].all()
    assert not mask[:, 42:78].any() and not mask[:, :18].any()
    out = peaking.mark(img.copy(), (10, 20, 250))
    assert tuple(out[5, 20]) == (10, 20, 250) and tuple(out[5, 5]) == (0, 0, 0)
    ro = img.copy()
    ro.flags.writeable = False
    assert peaking.mark(ro, (1, 2, 3)) is not ro  # a read-only picture is copied
