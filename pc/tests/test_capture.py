import io
import os
import random
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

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
    assert res.playable and res.kept and not res.at_stop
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
    assert res.error == "no video arrived while recording" and res.frames == 0
    assert not res.playable and not res.kept and not path.exists()


# -- a crash, and a disk error -----------------------------------------------

RECORD_AND_CRASH = textwrap.dedent("""
    import os, sys, time
    import numpy as np
    from phonecam import capture

    mic, folder = sys.argv[1], capture.Path(sys.argv[2])
    rec = capture.Recorder(("libx264",))
    print(rec.start(folder, 320, 180, 30, audio=mic != "no mic"), flush=True)
    frame, sound = np.full((270, 320), 128, np.uint8), np.full(480, 1000, np.int16).tobytes()  # a still picture
    start, frames, chunks = time.monotonic(), 0, 0
    while (t := time.monotonic() - start) < 9:
        if frames <= t * 30:
            rec.add_frame(frame, 320, 180)
            frames += 1
        while mic == "sound" and chunks <= t * 100:
            rec.add_audio(sound)
            chunks += 1
        time.sleep(0.005)
    os._exit(1)
""")


@pytest.fixture(scope="module")
def killed_recordings(tmp_path_factory):
    """Three programs that record for 9 s and then end without stop(), at the same time: {mic: file}."""
    env = {**os.environ, "PYTHONPATH": str(Path(capture.__file__).parents[1])}
    running = {}
    try:
        for mic in ("no mic", "sound", "silent mic"):
            folder = tmp_path_factory.mktemp("killed")
            running[mic] = subprocess.Popen([sys.executable, "-c", RECORD_AND_CRASH, mic, str(folder)], env=env,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        files = {}
        for mic, process in running.items():
            out, err = process.communicate(timeout=60)
            assert process.returncode == 1 and out.strip(), err
            files[mic] = Path(out.strip())
        yield files
        for path in files.values():
            path.unlink(missing_ok=True)
    finally:
        for process in running.values():
            process.kill()


def seconds_that_play(path):
    """How far the video decodes. The last packet of a cut file is often broken: stop there."""
    end = 0.0
    with av.open(str(path)) as c:
        try:
            for packet in c.demux(video=0):
                for frame in packet.decode():
                    end = max(end, frame.time)
        except av.FFmpegError:
            pass
    return end


@pytest.mark.parametrize("mic", ["no mic", "sound", "silent mic"])
def test_killed_recording_opens(killed_recordings, mic):
    assert seconds_that_play(killed_recordings[mic]) >= 4.5  # of 9: with a silent mic about 5.1


def mp4_boxes(path):
    """The names of the file's top-level boxes."""
    data, at, names = path.read_bytes(), 0, []
    while at + 8 <= len(data):
        size, name = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8].decode("latin-1")
        if size == 1:  # a 64-bit size follows the name
            size = int.from_bytes(data[at + 8:at + 16], "big")
        names.append(name)
        at += size or len(data)  # 0: up to the end of the file
    return names


def test_stopped_recording_is_an_ordinary_mp4(tmp_path):
    _rec, path, res = record(tmp_path, ("libx264",), [(320, 180)], seconds=3.0)
    assert res.error == ""
    boxes = mp4_boxes(path)
    assert "moov" in boxes and "moof" not in boxes


class FullDisk:
    """An output file whose disk is full after `packets` packets."""

    def __init__(self, container, packets):
        self._container, self._left = container, packets

    def __getattr__(self, name):
        return getattr(self._container, name)

    def mux(self, packet):
        if self._left == 0:
            raise OSError(28, "No space left on device")
        self._left -= 1
        self._container.mux(packet)


def test_a_write_error_shows_at_once(tmp_path, monkeypatch):
    real_open = av.open
    rec = capture.Recorder(("libx264",))
    with monkeypatch.context() as m:
        m.setattr(capture.av, "open", lambda *a, **k: FullDisk(real_open(*a, **k), 30))
        path = rec.start(tmp_path, 320, 180, 30, audio=False)
    assert rec.failed == ""
    for i in range(120):  # the encoder gives its first packets after some frames
        rec.add_frame(grey_nv12(320, 180, 16 + i), 320, 180)
        time.sleep(0.01)
        if rec.failed:
            break
    end = time.monotonic() + 1.0
    while not rec.failed and time.monotonic() < end:
        time.sleep(0.01)
    assert rec.failed == "No space left on device"  # without stop()

    waiting = rec._q.qsize()
    for _ in range(3):
        rec.add_frame(grey_nv12(320, 180), 320, 180)
    rec.add_audio(bytes(960))
    assert rec._q.qsize() == waiting and not rec._audio

    t = time.monotonic()
    res = rec.stop()
    assert time.monotonic() - t < 2.0
    assert res.error == "No space left on device" and res.frames >= 30 and not rec.recording
    assert res.playable and not res.at_stop
    assert seconds_that_play(path) > 0  # the part before the error is there

    rec.start(tmp_path, 160, 90, 30, audio=False)
    assert rec.failed == ""
    rec.add_frame(grey_nv12(160, 90), 160, 90)
    assert rec.stop().error == ""


@pytest.mark.parametrize("hangs_in", ["close", "check"])
def test_stop_does_not_wait_for_a_disk_that_hangs(tmp_path, monkeypatch, hangs_in):
    class HangingDisk(FullDisk):
        def close(self):
            if hangs_in == "close":
                closing.wait(20)
            self._container.close()

    def check(path):
        if hangs_in == "check":
            closing.wait(20)
        return real_check(path)

    closing, real_open, real_check = threading.Event(), av.open, capture.check_after_error
    monkeypatch.setattr(capture, "check_after_error", check)
    monkeypatch.setattr(capture, "FAILED_WAIT_S", 0.3)
    rec = capture.Recorder(("libx264",))
    with monkeypatch.context() as m:
        m.setattr(capture.av, "open", lambda *a, **k: HangingDisk(real_open(*a, **k), 0))
        rec.start(tmp_path, 320, 180, 30, audio=False)
    end = time.monotonic() + 5
    while not rec.failed and time.monotonic() < end:
        rec.add_frame(grey_nv12(320, 180), 320, 180)
        time.sleep(0.002)
    while not rec._q.full():  # frames that came just before the error
        rec._q.put_nowait((0.0, grey_nv12(320, 180), 320, 180))
    thread, t = rec._thread, time.monotonic()
    res = rec.stop()
    try:
        assert time.monotonic() - t < 2.0
        assert res.error == "No space left on device" and not rec.recording
        assert not res.playable and res.kept  # nobody could look into the file

        path = rec.start(tmp_path, 160, 90, 30, audio=False)  # the old file closes while a new one is recorded
        closing.set()
        thread.join(10)
        assert not thread.is_alive() and rec._result is None and rec.failed == ""
        rec.add_frame(grey_nv12(160, 90), 160, 90)
        res = rec.stop()
        assert (res.path, res.frames, res.error) == (path, 1, "") and path.exists()
    finally:
        closing.set()
        thread.join(10)


def test_an_error_after_stop_gave_up_is_not_the_next_recordings_error(tmp_path, monkeypatch):
    class SlowDisk(FullDisk):
        def mux(self, packet):
            writing.set()
            answer.wait(20)
            raise OSError(5, "Input/output error")

    writing, answer, real_open = threading.Event(), threading.Event(), av.open
    rec = capture.Recorder(("libx264",))
    with monkeypatch.context() as m:
        m.setattr(capture.av, "open", lambda *a, **k: SlowDisk(real_open(*a, **k), 0))
        rec.start(tmp_path, 160, 90, 30, audio=False)
    rec.add_frame(grey_nv12(160, 90), 160, 90)
    thread = rec._thread
    rec._q.put(None)
    assert writing.wait(5)
    monkeypatch.setattr(thread, "join", lambda timeout=None: None)  # as if stop() had waited its 30 s
    res = rec.stop()
    assert res.error == "the encoder did not finish" and res.at_stop and not res.playable and res.kept
    try:
        path = rec.start(tmp_path, 160, 90, 30, audio=False)
        answer.set()
        threading.Thread.join(thread, 10)
        assert not thread.is_alive() and rec._result is None and rec.failed == ""
        rec.add_frame(grey_nv12(160, 90), 160, 90)
        res = rec.stop()
        assert (res.path, res.frames, res.error) == (path, 1, "")
    finally:
        answer.set()


def test_sound_goes_into_its_own_recording_only(tmp_path, monkeypatch):
    class WaitingDisk(FullDisk):
        def mux(self, packet):
            writing.set()
            answer.wait(20)
            self._container.mux(packet)

    writing, answer, real_open = threading.Event(), threading.Event(), av.open
    rec = capture.Recorder(("libx264",))
    with monkeypatch.context() as m:
        m.setattr(capture.av, "open", lambda *a, **k: WaitingDisk(real_open(*a, **k), 0))
        rec.start(tmp_path, 160, 90, 30, audio=True)
    rec.add_frame(grey_nv12(160, 90), 160, 90)
    thread = rec._thread
    rec._q.put(None)
    assert writing.wait(5)
    monkeypatch.setattr(thread, "join", lambda timeout=None: None)  # as if stop() had waited its 30 s
    rec.stop()
    try:
        rec.start(tmp_path, 160, 90, 30, audio=True)
        for _ in range(50):
            rec.add_audio(LOUD)
        answer.set()  # the drive answers: the first recording is written to its end
        threading.Thread.join(thread, 10)
        assert not thread.is_alive() and len(rec._audio) == 50
        rec.add_frame(grey_nv12(160, 90), 160, 90)
        assert rec.stop().error == ""
    finally:
        answer.set()


class SmallDisk(io.FileIO):
    """The file of a recording on a disk with `room` bytes: then it can't grow, only what is there can change."""

    def __init__(self, path, room):
        super().__init__(path, "w")
        self.room = room

    def write(self, data):
        if self.tell() + len(data) > self.room:
            raise OSError(28, "No space left on device")
        return super().write(data)


class OnSmallDisk:
    """A container that writes to a SmallDisk and closes it at its end, like a file that FFmpeg opened."""

    def __init__(self, container, disk):
        self._container, self._disk = container, disk

    def __getattr__(self, name):
        return getattr(self._container, name)

    def close(self):
        try:
            self._container.close()
        finally:
            self._disk.close()


def start_on_small_disk(monkeypatch, rec, folder, room, audio=False):
    """rec.start(); FFmpeg itself meets the full disk, while it writes. Returns the path and the SmallDisk."""
    real_open, disks = av.open, []

    def open_on_disk(path, mode, options):
        disks.append(SmallDisk(path, room))
        return OnSmallDisk(real_open(disks[0], mode, format="mp4", options=options), disks[0])

    with monkeypatch.context() as m:
        m.setattr(capture.av, "open", open_on_disk)
        path = rec.start(folder, 160, 90, 30, audio=audio)
    return path, disks[0]


@pytest.mark.parametrize("audio, room, plays", [
    pytest.param(False, 1000, False, id="before the first part"),
    pytest.param(True, 1000, False, id="before the first part, silent mic"),
    pytest.param(False, 5000, True, id="after some parts"),
])
def test_after_a_write_error_the_result_says_what_is_left(tmp_path, monkeypatch, audio, room, plays):
    rec = capture.Recorder(("libx264",))
    path, _disk = start_on_small_disk(monkeypatch, rec, tmp_path, room, audio)
    record_live(rec, 12.0)
    assert rec.failed == "No space left on device"
    res = rec.stop()
    assert res.error == "No space left on device" and res.frames > 0 and not res.at_stop
    assert (res.playable, res.kept, path.exists()) == (plays, plays, plays)
    if plays:
        assert seconds_that_play(path) > 0.8


@pytest.mark.parametrize("seconds, plays", [
    pytest.param(0.5, False, id="in the first part"),
    pytest.param(1.2, False, id="in the encoder's last pictures"),  # they come at stop(), and end the first part
    pytest.param(3.0, True, id="after some parts"),
])
def test_an_error_at_stop_has_a_short_reason(tmp_path, monkeypatch, seconds, plays):
    rec = capture.Recorder(("libx264",))
    path, disk = start_on_small_disk(monkeypatch, rec, tmp_path, 1 << 40)
    record_live(rec, seconds)
    disk.room = max(1000, path.stat().st_size)
    res = rec.stop()
    assert res.error == "No space left on device" and res.at_stop
    assert (res.playable, res.kept, path.exists()) == (plays, plays, plays)
    if plays:
        assert seconds_that_play(path) > 0.8


def test_a_file_that_was_never_made_is_not_kept(tmp_path):
    assert capture.check_after_error(tmp_path / "a.mp4") == (False, False)
    assert capture.check_after_error(tmp_path / "no such drive" / "a.mp4") == (False, True)  # nobody knows


@pytest.mark.parametrize("size, kept", [(0, False), (4095, False), (4096, True), (100_000, True)])
def test_only_a_small_file_with_nothing_in_it_is_deleted(tmp_path, size, kept):
    path = tmp_path / "a.mp4"
    path.write_bytes(bytes(size))
    assert capture.check_after_error(path) == (False, kept) and path.exists() == kept


def test_a_small_recording_that_can_not_be_read_now_is_kept(tmp_path):
    import _winapi
    import msvcrt

    _rec, path, _res = record(tmp_path, ("libx264",), [(160, 90)], audio=False)
    assert path.stat().st_size < 4096
    # Another program reads the file, as a virus scanner does: it could be deleted, but not read
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 7, 0,  # 7: share all
                                _winapi.OPEN_EXISTING, 0, 0)
    with open(msvcrt.open_osfhandle(handle, os.O_RDWR), "r+b", buffering=0) as scanner:
        msvcrt.locking(scanner.fileno(), msvcrt.LK_NBLCK, 4096)
        assert capture.check_after_error(path) == (False, True)
        msvcrt.locking(scanner.fileno(), msvcrt.LK_UNLCK, 4096)
    assert capture.check_after_error(path) == (True, True) and seconds_that_play(path) > 0


def test_the_check_reads_only_the_start_of_a_long_recording(tmp_path, monkeypatch):
    class CountedFile(io.FileIO):
        def read(self, size=-1):
            data = super().read(size)
            was_read.append(len(data))
            return data

    rec, real_open, was_read = capture.Recorder(("libx264",)), av.open, []
    monkeypatch.setitem(capture.FILE_OPTIONS, "frag_duration", "20000")  # many parts, like a long recording
    path, disk = start_on_small_disk(monkeypatch, rec, tmp_path, 1 << 40)
    record_live(rec, 3.0)
    disk.room = path.stat().st_size
    assert rec.stop().playable
    with open(path, "ab") as f:
        f.write(path.read_bytes()[-20_000:] * 200)
    monkeypatch.setattr(capture.av, "open", lambda file, **k: real_open(CountedFile(file), **k))
    assert capture.check_after_error(path) == (True, True)
    assert 0 < sum(was_read) < 500_000 < path.stat().st_size


# -- the sound's place in the video ------------------------------------------

CHUNK = 480  # 10 ms, as the phone sends it
T0 = 100.0  # the first video frame


class Placed:
    """What SoundTrack made of `chunks`, [(said at, arrived at)]; take() runs at 30 fps for 12 s. Each chunk
    has its own value, so the result shows where it went."""

    def __init__(self, chunks):
        track, pieces, waiting = capture.SoundTrack(T0), [], list(enumerate(chunks, 1))
        now, written, self.most_behind = T0, 0, 0.0
        while now < T0 + 12:
            while waiting and waiting[0][1][1] <= now:
                value, (_said, arrived) = waiting.pop(0)
                track.add(arrived, np.full(CHUNK, value, np.int16).tobytes())
            for piece in track.take(now):
                pieces.append(piece)
                written += len(piece)
            self.most_behind = max(self.most_behind, now - T0 - written / capture.AUDIO_RATE)
            now += 1 / 30
        pieces += track.take(now, final=True)
        self.pcm = np.concatenate(pieces) if pieces else np.zeros(0, np.int16)
        assert self.pcm.dtype == np.int16
        self.silence = np.count_nonzero(self.pcm == 0) / capture.AUDIO_RATE
        self.cut = len(chunks) * 0.01 - np.count_nonzero(self.pcm) / capture.AUDIO_RATE
        # the end of each chunk that was written, against when that was said
        values, from_end = np.unique(self.pcm[::-1], return_index=True)
        self.place_error = max((abs((len(self.pcm) - i) / capture.AUDIO_RATE - (chunks[v - 1][0] + 0.01 - T0))
                                for v, i in zip(values.tolist(), from_end.tolist()) if v), default=0.0)

    def silence_at(self, start, end):
        """Seconds of silence between two times of the video."""
        return np.count_nonzero(self.pcm[int(start * 48000):int(end * 48000)] == 0) / 48000


def spoken(arrives=lambda t: t, start=0.0, end=10.0, without=(0.0, 0.0)):
    """A chunk every 10 ms from `start` to `end` (seconds of the video), sent 10 ms after it was said."""
    said = [T0 + k / 100 for k in range(round(start * 100), round(end * 100))]
    return [(t, arrives(t) + 0.01) for t in said if not without[0] <= t - T0 < without[1] - 1e-6]


def in_order(arrives):
    """TCP: sound comes late, never out of order, and at most 10 chunks in 1 ms."""
    last = [0.0]

    def arrives_in_order(t):
        last[0] = max(last[0] + 0.0001, arrives(t))
        return last[0]
    return arrives_in_order


def stalled(seconds):
    """Wi-Fi that stops 4 s into the video; what was said meanwhile comes in one burst."""
    return in_order(lambda t: max(t, T0 + 4 + seconds) if t >= T0 + 4 else t)


def weak_wifi(seconds):
    rnd = random.Random(1)
    return in_order(lambda t: t + rnd.random() * seconds)


@pytest.mark.parametrize("chunks, most_silence", [
    pytest.param(spoken(), 0, id="steady"),
    pytest.param(spoken(weak_wifi(0.01)), 0, id="10 ms jitter"),
    pytest.param(spoken(weak_wifi(0.15)), 0.1, id="150 ms jitter"),
    pytest.param(spoken(stalled(1.5)), 0, id="1.5 s stall"),
    pytest.param(spoken(stalled(2.8)), 0, id="2.8 s stall"),
])
def test_sound_that_is_only_late_is_written_as_it_was_said(chunks, most_silence):
    placed = Placed(chunks)
    assert placed.cut == pytest.approx(0, abs=1e-6)
    assert placed.silence <= most_silence and placed.place_error <= 0.1


@pytest.mark.parametrize("start", [2, 8])
def test_a_mic_that_starts_late_starts_late_in_the_video(start):
    placed = Placed(spoken(start=start))
    assert placed.silence_at(0, start) == pytest.approx(start, abs=0.1)
    assert placed.silence == pytest.approx(start, abs=0.1)
    assert placed.cut <= 0.1 and placed.place_error <= 0.1


@pytest.mark.parametrize("seconds", [3, 5])
def test_a_real_break_is_silence_of_the_same_length(seconds):
    placed = Placed(spoken(without=(3, 3 + seconds)))
    assert placed.silence_at(3, 3 + seconds) == pytest.approx(seconds, abs=0.1)
    assert placed.silence == pytest.approx(seconds, abs=0.1)
    assert placed.cut <= 0.1 and placed.place_error <= 0.1


def test_sound_from_before_the_video_is_cut():
    placed = Placed(spoken(start=-1))
    assert placed.cut == pytest.approx(1.0, abs=0.1)
    assert placed.silence == 0 and placed.place_error <= 0.1


def test_without_sound_the_track_is_silence_close_behind_the_video():
    placed = Placed([])
    assert placed.silence >= 12 - 3.6 and placed.most_behind <= 3.6


def test_silence_waits_longer_than_a_quiet_connection():
    from phonecam import net

    assert capture.FILL_AFTER_S > net.IDLE_TIMEOUT


def test_a_sound_chunk_with_half_a_sample_is_not_an_error():
    track = capture.SoundTrack(T0)
    track.add(T0, b"\x01\x00\x02")
    track.add(T0, b"")
    assert np.concatenate(track.take(T0, final=True)).tolist() == [1]


def test_waiting_sound_is_limited_and_what_is_left_keeps_its_place(monkeypatch):
    monkeypatch.setattr(capture, "SOUND_WAITING", 300)  # 3 s
    track = capture.SoundTrack(T0)
    for k in range(1000):  # 10 s of sound while nobody takes any
        track.add(T0 + k / 100 + 0.01, np.full(CHUNK, k + 1, np.int16).tobytes())
    pcm = np.concatenate(track.take(T0 + 10, final=True))
    assert np.count_nonzero(pcm) == 300 * CHUNK and pcm[-1] == 1000
    assert len(pcm) / capture.AUDIO_RATE == pytest.approx(10, abs=0.1)


# -- the sound in the file ---------------------------------------------------

LOUD = (8000 * np.sin(2 * np.pi * 1000 * np.arange(CHUNK) / 48000)).astype(np.int16).tobytes()  # 1 kHz, 10 ms


def record_live(rec, seconds, video=lambda t: True, mic=lambda t: None):
    """Give `rec` 30 frames and 100 chunks a second in real time; `video(t)` / `mic(t)` say what there is at t. It ends
    when the recording fails."""
    start, frames, chunks = time.monotonic(), 0, 0
    while (t := time.monotonic() - start) < seconds and not rec.failed:
        if frames <= t * 30:
            frames += 1
            if video(t):
                rec.add_frame(grey_nv12(160, 90), 160, 90)
        while chunks <= t * 100:
            pcm = mic(chunks / 100)
            chunks += 1
            if pcm is not None:
                rec.add_audio(pcm)
        time.sleep(0.003)


def loud_parts(path):
    """[(start, end)] of the parts of the file's sound that are loud, in seconds, and the sound's length."""
    with av.open(str(path)) as c:
        pcm = np.concatenate([f.to_ndarray().reshape(-1) for f in c.decode(audio=0)])
    level = np.abs(pcm[:len(pcm) // 960 * 960].reshape(-1, 960)).max(axis=1)  # each 20 ms
    edges = np.flatnonzero(np.diff(np.concatenate([[0], level > 0.05, [0]]).astype(int)))
    return [(a / 50, b / 50) for a, b in edges.reshape(-1, 2).tolist()], len(pcm) / 48000


def test_sound_in_the_file_is_in_time_with_the_video(tmp_path):
    rec = capture.Recorder(("libx264",))
    path = rec.start(tmp_path, 160, 90, 30, audio=True)
    # The mic is on 0.5 s before the first frame, loud from that frame on, and off from 1.0 to 2.0 s after it
    record_live(rec, 3.0, video=lambda t: t >= 0.5,
                mic=lambda t: bytes(960) if t < 0.5 else None if 1.5 <= t < 2.5 else LOUD)
    assert rec.stop().error == ""
    parts, length = loud_parts(path)
    assert np.array(parts) == pytest.approx(np.array([(0, 1.0), (2.0, 2.5)]), abs=0.12)
    assert length == pytest.approx(2.5, abs=0.12)


def test_sound_goes_on_while_the_video_pauses(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "SOUND_WAITING", 200)  # 2 s: less than the pause, more than HOLD_S + PAUSE_S
    rec = capture.Recorder(("libx264",))
    path = rec.start(tmp_path, 160, 90, 30, audio=True)
    record_live(rec, 4.0, video=lambda t: not 0.5 <= t < 3.5, mic=lambda t: LOUD)
    assert rec.stop().error == ""
    parts, _length = loud_parts(path)
    assert np.array(parts) == pytest.approx(np.array([(0, 4.0)]), abs=0.12)


def test_sound_that_waits_for_the_first_frame_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "SOUND_WAITING", 300)
    rec = capture.Recorder(("libx264",))
    rec.start(tmp_path, 160, 90, 30, audio=True)
    for _ in range(1000):
        rec.add_audio(LOUD)
    assert len(rec._audio) == 300
    rec.add_frame(grey_nv12(160, 90), 160, 90)
    assert rec.stop().error == ""


@pytest.mark.parametrize("seconds", [0.5, 5.0])
def test_a_silent_mic_still_gives_a_video(tmp_path, seconds):
    rec = capture.Recorder(("libx264",))
    path = rec.start(tmp_path, 160, 90, 30, audio=True)
    record_live(rec, seconds)
    res = rec.stop()
    assert res.error == ""
    with av.open(str(path)) as c:
        assert sum(1 for _ in c.decode(video=0)) == res.frames
