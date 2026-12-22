import socket
import threading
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


def test_new_layer_settings_are_checked_and_old_ones_get_defaults():
    old = Layer.from_dict({"path": "a.png", "anchor": 2})
    assert (old.rotation, old.key, old.speed, old.loop, old.under, old.dx, old.dy) == (0, 0, 100, True, False, 0, 0)
    wild = Layer.from_dict({"path": "a.png", "rotation": 999, "key": 7, "tolerance": -5, "speed": 1,
                            "loop": False, "under": True, "dx": 5000, "dy": -5000})
    assert (wild.rotation, wild.key, wild.tolerance, wild.speed) == (180, 2, 0, 25)
    assert (wild.loop, wild.under, wild.dx, wild.dy) == (False, True, 1000, -1000)
    assert Layer.from_dict(wild.to_dict()) == wild


def test_rotation_grows_the_box_and_the_offset_moves_it():
    assert ov.rotated_size(200, 100, 0) == (200, 100)
    assert ov.rotated_size(200, 100, 90) == (100, 200)
    bw, bh = ov.rotated_size(200, 100, 45)
    assert bw % 2 == 0 and bh % 2 == 0 and bw > 200 and bh > 200
    base = place(Layer("x", anchor=4, size=25, margin=0), W, H, 200, 100)
    turned = place(Layer("x", anchor=4, size=25, margin=0, rotation=30), W, H, 200, 100)
    assert turned[2] > base[2] and turned[3] > base[3]
    assert abs((turned[0] + turned[2] / 2) - (base[0] + base[2] / 2)) <= 2  # still centred
    moved = place(Layer("x", anchor=4, size=25, margin=0, dx=100, dy=-100), W, H, 200, 100)
    assert (moved[0] - base[0], moved[1] - base[1]) == (64, -36)


def test_rotate_quarter_turns_are_exact_and_other_angles_clear_the_corners():
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (255, 0, 0, 255)
    rgba[0, 0] = (0, 255, 0, 255)
    q = ov.rotate(rgba, 90)  # clockwise: the top-left pixel goes to the top right
    assert q.shape == (20, 10, 4) and tuple(q[0, -1]) == (0, 255, 0, 255)
    t = ov.rotate(np.full((40, 40, 4), 255, np.uint8), 45)
    assert t.shape[:2] == ov.rotated_size(40, 40, 45)[::-1]
    assert t[0, 0, 3] == 0 and t[t.shape[0] // 2, t.shape[1] // 2, 3] == 255
    assert (t[..., :3][t[..., 3] > 0] > 250).all()  # premultiplied: no dark fringe on the edges


def test_chroma_key_clears_green_and_keeps_the_rest():
    rgba = np.zeros((4, 4, 4), np.uint8)
    rgba[...] = (30, 220, 40, 255)  # screen green
    rgba[0, 0] = (200, 40, 40, 255)  # red stays
    rgba[0, 1] = (60, 110, 60, 255)  # a greyish green: kept at the default amount
    out = ov.chroma_key(rgba, 1, 40)
    assert out[1, 1, 3] == 0 and out[0, 0, 3] == 255 and out[0, 1, 3] == 255
    assert ov.chroma_key(rgba, 1, 100)[0, 1, 3] < 255  # more amount removes more
    assert ov.chroma_key(rgba, 2, 40)[1, 1, 3] == 255  # a blue key leaves green alone
    assert ov.chroma_key(rgba, 0, 40) is rgba


def test_layers_under_the_effects_are_blended_only_in_their_pass(half_red, tmp_path):
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, anchor=0, size=25, margin=0, under=True)])
    assert stack.has_under() and not stack.has_over()
    buf = black()
    stack.apply(buf, W, H)  # the pass on top: nothing
    assert (buf[:H] == 16).all()
    stack.apply(buf, W, H, under=True)
    assert buf[10, 10] == RED_YUV[0]
    assert stack.layer_at(0.01, 0.01) == 0 and stack.layer_at(0.9, 0.9) is None
    stack.close()


def test_layer_at_prefers_the_top_layer(half_red):
    stack = OverlayStack()
    stack.set_layers([Layer(half_red, anchor=0, size=25, margin=0), Layer(half_red, anchor=0, size=10, margin=0)])
    stack.apply(black(), W, H)
    assert stack.layer_at(0.01, 0.01) == 1  # both cover it: the one drawn last
    assert stack.layer_at(0.2, 0.2) == 0
    stack.close()


def test_a_gif_set_to_play_once_stops_on_its_last_frame(tmp_path):
    gif = write_gif(tmp_path / "three.gif", [(255, 0, 0), (0, 255, 0), (0, 0, 255)])
    stack = OverlayStack()
    stack.set_layers([Layer(gif, anchor=0, size=10, margin=0, loop=False, speed=400)])
    media = next(iter(stack._media.values()))
    time.sleep(1.0)  # 0.3 s of GIF at 4x
    serial = media.frame()[1]
    time.sleep(0.4)
    assert media.frame()[1] == serial <= 3
    buf = black()
    stack.apply(buf, W, H)
    assert int(buf[10, 10]) < 60  # blue (Y ~ 32), the last frame
    stack.close()


@pytest.mark.parametrize("path, ok", [
    (r"C:\Logos\a.png", True), ("d:/logos/a.png", True),
    ("http://host/a.png", False), (r"\\server\share\a.png", False), ("//server/share/a.png", False),
    (r"\\?\UNC\server\share\a.png", False), (r"\\.\pipe\x", False), (r"concat:C:\a.png", False),
    ("file:C:/a.png", False), ("C:a.png", False), ("a.png", False), ("", False),
    ("C:\\a\nb.png", False), ("C:\\a\tb.png", False), ("C:\\a.png\n", False), ("C:\\\x00.png", False),
])
def test_only_paths_on_a_drive_are_local(path, ok):
    assert ov.is_local_path(path) is ok


@pytest.mark.parametrize("path", ["http://127.0.0.1:9/a.png", r"\\127.0.0.1\x\a.png"])
def test_media_refuses_paths_that_are_not_local(path, monkeypatch):
    monkeypatch.setattr(ov.av, "open", lambda *a, **k: pytest.fail("the path was opened"))
    with pytest.raises(ov.OverlayError, match="not a file on this PC"):
        ov.Media(path)


def test_overlay_files_are_read_with_the_file_protocol_only(tmp_path, monkeypatch):
    gif = write_gif(tmp_path / "blink.gif", [(255, 0, 0), (0, 0, 255)])
    calls, real = [], av.open

    def spy(*args, **kwargs):
        calls.append(kwargs.get("options"))
        return real(*args, **kwargs)

    monkeypatch.setattr(ov.av, "open", spy)
    media = ov.Media(gif)
    end = time.monotonic() + 3
    while len(calls) < 2 and time.monotonic() < end:  # the second call is the player thread's
        time.sleep(0.01)
    media.close()
    assert len(calls) >= 2
    assert all(o == {"protocol_whitelist": "file"} for o in calls), calls


def test_a_local_playlist_does_not_reach_a_server(tmp_path):
    connected = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        def serve():
            try:
                while True:
                    conn, address = server.accept()
                    connected.append(address)
                    conn.close()  # at once: a reader that did connect fails fast and does not hang
            except OSError:
                pass  # the test closed the listener

        threading.Thread(target=serve, daemon=True).start()
        playlist = tmp_path / "clip.m3u8"
        playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n"
                            f"http://127.0.0.1:{server.getsockname()[1]}/x.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
        with pytest.raises(ov.OverlayError):
            ov.Media(str(playlist))
        time.sleep(0.2)
        assert not connected
