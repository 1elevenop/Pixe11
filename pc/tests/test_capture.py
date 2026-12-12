import time

import av
import numpy as np
import pytest

from phonecam import capture


def grey_nv12(w, h, y=128):
    buf = np.full((h * 3 // 2, w), 128, np.uint8)
    buf[:h] = y
    return buf


def test_capture_path_is_new_every_time(tmp_path):
    a = capture.capture_path(tmp_path, "photo", "png", now=0)
    a.write_bytes(b"x")
    b = capture.capture_path(tmp_path, "photo", "png", now=0)
    assert a.name.startswith("Pixe11 photo ") and a.suffix == ".png"
    assert b != a and b.name.endswith("(2).png")


def test_default_folders_are_pixe11_subfolders():
    assert capture.default_photos_dir().name == "Pixe11"
    assert capture.default_videos_dir().name == "Pixe11"


def test_save_photo_writes_a_png_of_the_frame(tmp_path):
    folder = tmp_path / "made"  # created on demand
    path = capture.save_photo(grey_nv12(64, 48, y=126), 64, 48, folder)
    assert path.parent == folder and path.exists()
    with av.open(str(path)) as c:
        rgb = next(c.decode(video=0)).to_ndarray(format="rgb24")
    assert rgb.shape == (48, 64, 3)
    # limited-range Y 126, neutral chroma -> full-range grey (126 - 16) * 255 / 219 = 128
    assert abs(int(rgb.mean()) - 128) <= 2


def record(tmp_path, encoders, sizes, audio=True, seconds=0.6, fps=30):
    rec = capture.Recorder(encoders)
    path = rec.start(tmp_path, *sizes[0], fps, audio=audio)
    assert rec.recording
    end, i = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        w, h = sizes[i % len(sizes)]
        rec.add_frame(grey_nv12(w, h, 16 + i % 200), w, h)
        if audio:
            rec.add_audio(np.zeros(1600, np.int16).tobytes())
        i += 1
        time.sleep(1 / fps)
    return rec, path, rec.stop()


def test_recording_writes_h264_and_aac(tmp_path):
    rec, path, res = record(tmp_path, ("libx264",), [(320, 180)])
    assert not rec.recording
    assert res.error == "" and res.path == path and res.encoder == "libx264"
    assert res.frames >= 10 and res.dropped == 0
    with av.open(str(path)) as c:
        v, a = c.streams.video[0], c.streams.audio[0]
        assert (v.codec_context.name, v.width, v.height) == ("h264", 320, 180)
        assert a.codec_context.name == "aac" and a.rate == capture.AUDIO_RATE
        assert sum(1 for _ in c.decode(video=0)) == res.frames
    assert 0.3 < res.seconds < 1.5


def test_frames_of_another_size_are_scaled_to_the_recording(tmp_path):
    _rec, path, res = record(tmp_path, ("libx264",), [(320, 180), (640, 360), (200, 200)], audio=False)
    assert res.error == ""
    with av.open(str(path)) as c:
        assert not c.streams.audio
        sizes = {(f.width, f.height) for f in c.decode(video=0)}
    assert sizes == {(320, 180)}


def test_falls_back_to_the_next_encoder(tmp_path):
    rec = capture.Recorder(("no_such_encoder", "libx264"))
    rec.start(tmp_path, 160, 90, 30, audio=False)
    assert rec.encoder == "libx264"
    rec.add_frame(grey_nv12(160, 90), 160, 90)
    assert rec.stop().error == ""


def test_no_encoder_at_all_raises_and_leaves_no_file(tmp_path):
    rec = capture.Recorder(("no_such_encoder",))
    with pytest.raises(RuntimeError):
        rec.start(tmp_path, 160, 90, 30, audio=False)
    assert not rec.recording and list(tmp_path.iterdir()) == []


def test_idle_recorder_ignores_frames_and_stop():
    rec = capture.Recorder()
    rec.add_frame(grey_nv12(16, 16), 16, 16)
    rec.add_audio(b"\x00\x00")
    assert rec.stop() is None and rec.elapsed() == 0.0


def test_a_full_queue_drops_from_the_recording_not_the_caller(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "VIDEO_QUEUE", 1)
    rec = capture.Recorder(("libx264",))
    rec.start(tmp_path, 320, 180, 30, audio=False)
    t = time.perf_counter()
    for i in range(50):  # much faster than it can encode
        rec.add_frame(grey_nv12(320, 180, 16 + i), 320, 180)
    assert time.perf_counter() - t < 0.5  # never waits for the encoder
    res = rec.stop()
    assert res.dropped > 0 and res.frames + res.dropped == 50 and res.error == ""


def test_a_recording_without_frames_is_an_error_not_an_empty_file(tmp_path):
    rec = capture.Recorder(("libx264",))
    path = rec.start(tmp_path, 160, 90, 30, audio=False)
    res = rec.stop()
    assert res.error and res.frames == 0 and not path.exists()
