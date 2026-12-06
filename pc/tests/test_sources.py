from fractions import Fraction

import av
import numpy as np
import pytest

from phonecam.sources import ImageSource, SourceError, fit_size, parse_dshow_devices


def test_parse_dshow_device_list():
    msgs = ['"Integrated Camera"', '(video', ')', '', 'Alternative name "@device_pnp_x"',
            '"Pixe11"', '(video', ')', '"Microphone (Realtek)"', '(audio', ')',
            '"OBS Virtual Camera"', '(none', ')']
    assert parse_dshow_devices(msgs) == ["Integrated Camera", "Pixe11"]


def test_fit_size_keeps_aspect_in_multiples_of_four():
    assert fit_size(4000, 3000) == (1440, 1080)
    assert fit_size(802, 600) == (800, 600)
    assert fit_size(3, 3) == (4, 4)


def write_clip(path, greys, *, codec, fmt, pix_fmt, rate=None, delays=None):
    """A small clip of flat grey frames. `delays` (seconds per frame) sets the timestamps of a GIF."""
    c = av.open(str(path), "w", format=fmt)
    s = c.add_stream(codec, rate=rate) if rate else c.add_stream(codec)
    s.width, s.height, s.pix_fmt = 64, 48, pix_fmt
    if delays:
        s.time_base = Fraction(1, 100)
    t, durations = 0.0, []

    def mux(packets):
        for pkt in packets:
            if delays:  # the GIF muxer takes each frame's delay from its packet's duration
                pkt.duration = durations.pop(0)
            c.mux(pkt)

    for i, g in enumerate(greys):
        f = av.VideoFrame.from_ndarray(np.full((48, 64, 3), g, np.uint8), format="rgb24")
        if delays:
            f.pts, f.time_base = round(t * 100), Fraction(1, 100)
            durations.append(round(delays[i] * 100))
            t += delays[i]
        else:
            f.pts = i
        mux(s.encode(f))
    mux(s.encode())
    c.close()


def luma(frame) -> float:
    return float(frame.to_ndarray()[:48].mean())


def test_gif_plays_its_own_delays_and_loops(tmp_path):
    path = tmp_path / "blink.gif"
    write_clip(path, [0, 128, 255], codec="gif", fmt="gif", pix_fmt="rgb8", delays=[0.1, 0.1, 0.3])
    # the GIF muxer rounds the delays its own way: take the timing from the written file
    with av.open(str(path)) as c:
        frames = [(f.time, float(f.duration * f.time_base)) for f in c.decode(video=0)]
    assert len(frames) == 3 and frames[0][1] != frames[2][1]  # unequal delays, so timing matters
    loop = frames[-1][0] + frames[-1][1]

    def expected(t):  # which frame is on screen at time t: frame k is grey (0, 128, 255)[k]
        t %= loop
        return [k for k, (start, _d) in enumerate(frames) if start <= t + 1e-6][-1]

    level = {0: 16, 1: 126, 2: 235}  # those greys as limited-range Y

    src = ImageSource(str(path))
    try:
        assert src.open() == 30 and src.animated
        n = round(loop * 30) + 8  # past one loop
        seen = [luma(src.read()) for _ in range(n)]  # read i shows time i/30
    finally:
        src.close()
    assert all(abs(v - level[expected(i / 30)]) < 12 for i, v in enumerate(seen)), seen


def test_video_runs_at_its_frame_rate_and_loops(tmp_path):
    path = tmp_path / "ramp.mp4"
    greys = [20, 60, 100, 140, 180, 220]
    write_clip(path, greys, codec="mpeg4", fmt="mp4", pix_fmt="yuv420p", rate=10)
    src = ImageSource(str(path))
    try:
        assert src.open() == 10 and src.animated
        seen = [luma(src.read()) for _ in range(14)]
    finally:
        src.close()
    expected = (greys * 3)[:14]  # one file frame per read, then from the start again
    assert all(abs(v - e) < 25 for v, e in zip(seen, expected)), seen


def test_still_image_is_not_animated(tmp_path):
    path = tmp_path / "one.png"
    write_clip(path, [90], codec="png", fmt="image2", pix_fmt="rgb24")
    src = ImageSource(str(path))
    assert src.open() == 30 and not src.animated
    assert src.read() is src.read()
    src.close()


def test_file_without_picture_fails_cleanly(tmp_path):
    path = tmp_path / "empty.mp4"
    path.write_bytes(b"not a video")
    with pytest.raises(SourceError, match="cannot open empty.mp4"):
        ImageSource(str(path)).open()
