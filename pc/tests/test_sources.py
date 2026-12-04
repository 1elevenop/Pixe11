from phonecam.sources import fit_size, parse_dshow_devices


def test_parse_dshow_device_list():
    msgs = ['"Integrated Camera"', '(video', ')', '', 'Alternative name "@device_pnp_x"',
            '"EyeX1"', '(video', ')', '"Microphone (Realtek)"', '(audio', ')',
            '"OBS Virtual Camera"', '(none', ')']
    assert parse_dshow_devices(msgs) == ["Integrated Camera", "EyeX1"]


def test_fit_size_keeps_aspect_in_multiples_of_four():
    assert fit_size(4000, 3000) == (1440, 1080)
    assert fit_size(802, 600) == (800, 600)
    assert fit_size(3, 3) == (4, 4)


# -- videos and GIFs ------------------------------------------------------------------------------

import av
import numpy as np
import pytest

from phonecam.sources import ImageSource, SourceError, VideoSource, is_animated, media_source


def _write_video(path, n: int, fps: int, codec: str = "libx264", fmt: str = "yuv420p") -> None:
    """n frames whose grey level is 20 * index (frame k is easy to recognise)."""
    with av.open(str(path), "w") as c:
        s = c.add_stream(codec, rate=fps)
        s.width, s.height, s.pix_fmt = 64, 48, fmt
        for k in range(n):
            img = np.full((48, 64, 3), 20 * k + 20, np.uint8)
            for pkt in s.encode(av.VideoFrame.from_ndarray(img, format="rgb24")):
                c.mux(pkt)
        for pkt in s.encode():
            c.mux(pkt)


def _grey(frame) -> int:
    return int(frame.to_ndarray()[:48].mean())


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("name,codec,fmt", [("a.mp4", "libx264", "yuv420p"), ("a.gif", "gif", "rgb8")])
def test_video_source_plays_by_the_clock_and_loops(tmp_path, name, codec, fmt):
    path = tmp_path / name
    _write_video(path, 4, 10, codec, fmt)  # 4 frames of 0.1 s
    assert is_animated(str(path)) and isinstance(media_source(str(path)), VideoSource)
    clock = _Clock()
    src = VideoSource(str(path), clock=clock)
    assert src.open() == 30
    clock.t += 0.05  # sample mid-frame
    levels = []
    for _ in range(10):  # 0.0 .. 0.9 s: two loops of four frames, then two more
        f = src.read()
        assert (f.format.name, f.width, f.height) == ("nv12", 64, 48)
        levels.append(_grey(f))
        clock.t += 0.1
    order = [levels[0], levels[1], levels[2], levels[3]]
    assert order == sorted(order) and len(set(order)) == 4  # one new frame per 0.1 s
    assert levels[4:8] == levels[0:4] and levels[8:10] == levels[0:2]  # looped
    src.close()


def test_video_source_repeats_frames_between_ticks_and_skips_after_a_stall(tmp_path):
    path = tmp_path / "a.mp4"
    _write_video(path, 4, 10)
    clock = _Clock()
    src = VideoSource(str(path), clock=clock)
    src.open()
    a = _grey(src.read())
    clock.t += 0.03
    assert _grey(src.read()) == a  # 30 fps out of a 10 fps file: the frame repeats
    clock.t += 60  # a long stall does not decode a minute of frames to catch up
    src.read()
    src.close()


def test_still_files_stay_images_and_bad_files_fail(tmp_path):
    still = tmp_path / "one.gif"
    _write_video(still, 1, 10, "gif", "rgb8")
    assert not is_animated(str(still)) and isinstance(media_source(str(still)), ImageSource)
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    assert not is_animated(str(bad))
    with pytest.raises(SourceError):
        VideoSource(str(bad)).open()
