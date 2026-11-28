import numpy as np
import sounddevice

from phonecam import audio
from phonecam.audio import AudioOut, JitterBuffer, find_output_device

MS = 96  # bytes per millisecond at 48 kHz mono s16le


def test_silence_until_target():
    jb = JitterBuffer()
    jb.push(bytes([1]) * (20 * MS))
    assert jb.pull(480) == bytes(960)


def test_plays_after_target():
    jb = JitterBuffer()
    ramp = np.arange(1, 2881, dtype="<i2").tobytes()  # 60 ms
    jb.push(ramp)
    assert jb.pull(480) == ramp[:960]


def test_underrun_returns_to_filling():
    jb = JitterBuffer()
    jb.push(bytes([7]) * (40 * MS))
    assert jb.pull(480) == bytes([7]) * 960  # 10 ms of the 40 ms buffered
    assert jb.pull(1920) == bytes([7]) * 2880 + bytes(960)  # drains, pads, underruns
    jb.push(bytes([9]) * (20 * MS))  # below target again: silence
    assert jb.pull(480) == bytes(960)


def test_overflow_drops_oldest():
    jb = JitterBuffer()
    pcm = np.arange(14400, dtype="<i2").tobytes()  # 300 ms
    jb.push(pcm)
    assert jb.buffered_ms == 200
    out = jb.pull(480)
    assert out == pcm[-200 * MS:][:960]
    assert np.frombuffer(out, "<i2")[0] == 14400 - 9600


def test_pull_always_exact_size():
    jb = JitterBuffer()
    assert len(jb.pull(480)) == 960


def test_missing_device_reports_error(monkeypatch):
    monkeypatch.setattr(sounddevice, "query_devices", lambda *a, **k: [])
    out = AudioOut()
    assert out.start() is False
    assert "VB-Cable" in out.error
    out.stop()
    out.stop()


def test_find_output_device_prefers_wasapi(monkeypatch):
    devs = [
        {"name": "CABLE Input (VB-Audio)", "max_output_channels": 2, "hostapi": 0},
        {"name": "Mic cable input", "max_output_channels": 0, "hostapi": 1},
        {"name": "cable input (VB-Audio Virtual Cable)", "max_output_channels": 2, "hostapi": 1},
    ]
    monkeypatch.setattr(sounddevice, "query_devices", lambda *a, **k: devs)
    monkeypatch.setattr(sounddevice, "query_hostapis",
                        lambda *a, **k: [{"name": "MME"}, {"name": "Windows WASAPI"}])
    assert find_output_device() == 2
    assert find_output_device("nothing-here") is None


def test_start_stream_failure_sets_error(monkeypatch):
    monkeypatch.setattr(audio, "find_output_device", lambda s: 3)

    def boom(**kw):
        raise RuntimeError("device busy")

    monkeypatch.setattr(sounddevice, "RawOutputStream", boom)
    out = AudioOut()
    assert out.start() is False
    assert "device busy" in out.error


def test_start_push_stop_with_stream(monkeypatch):
    monkeypatch.setattr(audio, "find_output_device", lambda s: 3)
    created = {}

    class FakeStream:
        def __init__(self, **kw):
            created.update(kw)
            self.started = self.closed = False

        def start(self):
            self.started = True

        def stop(self):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(sounddevice, "RawOutputStream", FakeStream)
    out = AudioOut()
    assert out.start() is True
    assert created["samplerate"] == 48000 and created["device"] == 3
    assert created["blocksize"] == 480 and created["dtype"] == "int16"
    out.push(bytes([5]) * (50 * MS))
    buf = bytearray(960)
    created["callback"](buf, 480, None, None)
    assert bytes(buf) == bytes([5]) * 960
    stream = out._stream
    out.stop()
    out.stop()
    assert stream.closed
