import time

import av
import numpy as np
import pytest

from phonecam import overlay as ov
from phonecam.overlay import Layer, OverlayStack, place

W, H = 640, 360
RED_YUV = (63, 102, 240)  # BT.709 limited range


def write_png(path, rgba):
    h, w = rgba.shape[:2]
    with av.open(str(path), "w", format="image2") as c:
        s = c.add_stream("png")
        s.width, s.height, s.pix_fmt = w, h, "rgba"
        for pkt in s.encode(av.VideoFrame.from_ndarray(rgba, format="rgba")):
            c.mux(pkt)
        for pkt in s.encode():
            c.mux(pkt)
    return str(path)


def write_gif(path, colours, size=(32, 32)):
    with av.open(str(path), "w") as c:
        s = c.add_stream("gif", rate=10)
        s.width, s.height, s.pix_fmt = size[0], size[1], "rgb8"
        for rgb in colours:
            img = np.zeros((size[1], size[0], 3), np.uint8)
            img[:] = rgb
            for pkt in s.encode(av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="rgb8")):
                c.mux(pkt)
        for pkt in s.encode():
            c.mux(pkt)
    return str(path)


def black():
    buf = np.full((H * 3 // 2, W), 128, np.uint8)
    buf[:H] = 16
    return buf


@pytest.fixture
def half_red(tmp_path):
    """200x100: the left half opaque red, the right half transparent."""
    rgba = np.zeros((100, 200, 4), np.uint8)
    rgba[:, :100] = (255, 0, 0, 255)
    return write_png(tmp_path / "logo.png", rgba)


def test_place_follows_the_anchor_size_and_margin():
    layer = Layer("x.png", anchor=0, size=25, margin=10)  # 160 wide, 36 px margin (10% of 360)
    assert place(layer, W, H, 200, 100) == (36, 36, 160, 80)
    assert place(Layer("x", anchor=8, size=25, margin=10), W, H, 200, 100) == (640 - 160 - 36, 360 - 80 - 36, 160, 80)
    x, y, w, h = place(Layer("x", anchor=4, size=25, margin=0), W, H, 200, 100)
    assert (x + w // 2, y + h // 2) == (W // 2, H // 2)
    assert all(v % 2 == 0 for v in place(Layer("x", anchor=5, size=33, margin=7), 642, 362, 333, 111))


def test_stored_layers_are_checked():
    assert ov.layers_from_json([{"path": "a.png", "size": 500, "anchor": -3, "opacity": "x"}, {"nope": 1}, 5]) == \
        [Layer("a.png", anchor=0, size=100, opacity=100)]
    layers = [Layer("a.png"), Layer("b.gif", visible=False, anchor=2, size=40, margin=0, opacity=50)]
    assert ov.layers_from_json(ov.layers_to_json(layers)) == layers
    assert ov.layers_from_json("junk") == []


def test_opaque_parts_cover_transparent_parts_leave_the_picture(half_red):
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, anchor=0, size=50, margin=0)])  # 320x160 at the top left
    buf = black()
    stack.apply(buf, W, H)
    assert buf[80, 80] == RED_YUV[0] and tuple(buf[H + 40, 80:82]) == RED_YUV[1:]
    assert buf[80, 240] == 16 and tuple(buf[H + 40, 240:242]) == (128, 128)  # transparent half
    assert buf[300, 500] == 16  # outside the layer
    stack.close()


def test_opacity_mixes_and_the_layer_is_clipped_at_the_edges(half_red):
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, anchor=8, size=50, margin=0, opacity=50)])
    buf = black()
    stack.apply(buf, W, H)
    assert abs(int(buf[H - 10, W - 300]) - (16 + RED_YUV[0]) // 2) <= 1  # half red over black
    big = OverlayStack()  # 200% would reach far past the frame: only the inside is drawn, no error
    big.set_layers([Layer(half_red, anchor=0, size=100, margin=25)])
    big.apply(black(), W, H)
    stack.close()
    big.close()


def test_hidden_and_unreadable_layers_are_left_out(half_red, tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a picture")
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, visible=False), Layer(str(bad))])
    assert not stack and str(bad) in stack.errors
    buf = black()
    stack.apply(buf, W, H)
    assert (buf[:H] == 16).all()
    stack.close()


def test_a_gif_plays_on_its_own_thread(tmp_path):
    gif = write_gif(tmp_path / "blink.gif", [(255, 0, 0), (0, 0, 255)] * 3)
    stack = OverlayStack()
    stack.set_layers([Layer(gif, anchor=0, size=10, margin=0)])
    seen = set()
    end = time.monotonic() + 3
    while len(seen) < 2 and time.monotonic() < end:
        buf = black()
        stack.apply(buf, W, H)
        seen.add(int(buf[10, 10]))
        time.sleep(0.02)
    assert len(seen) == 2, seen  # red and blue frames both shown
    stack.close()


def test_blend_cost_for_a_quarter_frame_layer(half_red):
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, size=50)])
    buf = np.full((1080 * 3 // 2, 1920), 128, np.uint8)
    stack.apply(buf, 1920, 1080)  # prepares once
    t = time.perf_counter()
    for _ in range(20):
        stack.apply(buf, 1920, 1080)
    assert (time.perf_counter() - t) / 20 < 0.010  # ~1.3 ms here
    stack.close()
