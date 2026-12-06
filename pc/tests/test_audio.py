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


def test_overflow_drops_oldest_down_to_target():
    jb = JitterBuffer()
    pcm = np.arange(14400, dtype="<i2").tobytes()  # 300 ms
    jb.push(pcm)
    assert jb.buffered_ms == 40  # back to the target, not just under a cap
    out = jb.pull(480)
    assert out == pcm[-40 * MS:][:960]
    assert np.frombuffer(out, "<i2")[0] == 14400 - 1920


def _run(jb, ticks, push_frames=480, pull_frames=480, pushing=True):
    """Simulate `ticks` 10 ms output callbacks, each after one 10 ms chunk arrives; returns the
    pulled audio. `buffered_ms` read afterwards is the level just after a pull (target - 10 ms)."""
    out = bytearray()
    for _ in range(ticks):
        if pushing:
            jb.push(bytes([1, 0]) * push_frames)
        out += jb.pull(pull_frames)
    return bytes(out)


def test_latency_recovers_after_stall_and_burst():
    """Review I2: 150 ms stall, then the phone flushes 1.5 s of backlog, then 10 s steady.
    The buffer used to stay at ~190 ms for the rest of the session."""
    jb = JitterBuffer()
    _run(jb, 200)  # 2 s steady
    steady = jb.buffered_ms
    assert steady == 30  # 40 ms target, read just after a 10 ms pull
    _run(jb, 15, pushing=False)  # 150 ms stall: underrun, back to filling
    for _ in range(150):  # 1.5 s of audio arrives in one burst
        jb.push(bytes([1, 0]) * 480)
    assert jb.buffered_ms <= 80
    _run(jb, 1000)  # 10 s steady
    assert abs(jb.buffered_ms - steady) <= 20


def test_fast_phone_clock_drift_stays_bounded():
    jb = JitterBuffer()
    _run(jb, 10)
    levels = []
    for _ in range(60):  # 60 s at +2000 ppm (one extra sample per block): far worse than real clocks
        _run(jb, 100, push_frames=481)
        levels.append(jb.buffered_ms)
    assert max(levels) <= 51  # target + slack, read just after a pull: held by dropped single samples


def test_slow_phone_clock_drift_does_not_underrun():
    jb = JitterBuffer()
    _run(jb, 10)
    out = _run(jb, 6000, push_frames=479)  # 60 s at -2000 ppm
    assert bytes(2) * 480 not in out[960 * 10:]  # no silent block once playing
    assert jb.buffered_ms >= 9  # held near target - slack (read just after a pull)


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


def test_mic_name_is_the_full_wasapi_recording_device(monkeypatch):
    devs = [
        {"name": "CABLE Input (VB-Audio Virtual C", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 0},
        {"name": "CABLE Output (VB-Audio Virtual ", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 0},
        {"name": "CABLE Output (VB-Audio Virtual Cable)", "max_input_channels": 2, "max_output_channels": 0,
         "hostapi": 1},
    ]
    monkeypatch.setattr(sounddevice, "query_devices", lambda i=None, *a, **k: devs if i is None else devs[i])
    monkeypatch.setattr(sounddevice, "query_hostapis",
                        lambda *a, **k: [{"name": "MME"}, {"name": "Windows WASAPI"}])
    assert audio.mic_name() == "CABLE Output (VB-Audio Virtual Cable)"
    assert audio.find_device("CABLE Input", output=False) is None  # the playback side is not a mic


def test_mic_name_after_rename_in_windows(monkeypatch):
    devs = [
        {"name": "CABLE Input (VB-Audio Virtual Cable)", "max_input_channels": 0, "max_output_channels": 2,
         "hostapi": 0},
        {"name": "Pixe11 Microphone (VB-Audio Virt", "max_input_channels": 16, "max_output_channels": 0,
         "hostapi": 1},
        {"name": "Pixe11 Microphone (VB-Audio Virtual Cable)", "max_input_channels": 16, "max_output_channels": 0,
         "hostapi": 2},
        {"name": "Pixe11 Microphone (VB-Audio Virtual Cable)", "max_input_channels": 2, "max_output_channels": 0,
         "hostapi": 0},
        # WDM-KS keeps the kernel pin's name, which still says "CABLE Output" (seen 2026-12-03)
        {"name": "CABLE Output (VB-Audio Point)", "max_input_channels": 16, "max_output_channels": 0,
         "hostapi": 3},
    ]
    monkeypatch.setattr(sounddevice, "query_devices", lambda i=None, *a, **k: devs if i is None else devs[i])
    monkeypatch.setattr(sounddevice, "query_hostapis", lambda *a, **k: [
        {"name": "Windows WASAPI"}, {"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WDM-KS"}])
    assert audio.mic_name() == "Pixe11 Microphone (VB-Audio Virtual Cable)"
    assert sounddevice.query_devices(audio.find_device("(VB-Audio Virtual Cable)", output=False))["hostapi"] == 0
    assert audio.cable_present()


def test_cable_present(monkeypatch):
    monkeypatch.setattr(sounddevice, "query_devices", lambda *a, **k: [])
    assert not audio.cable_present()

    def boom(*a, **k):
        raise RuntimeError("PortAudio not initialized")

    monkeypatch.setattr(sounddevice, "query_devices", boom)
    assert not audio.cable_present()


def test_mic_name_missing_and_failure(monkeypatch):
    monkeypatch.setattr(sounddevice, "query_devices", lambda *a, **k: [])
    assert audio.mic_name() is None

    def boom(*a, **k):
        raise RuntimeError("PortAudio not initialized")

    monkeypatch.setattr(sounddevice, "query_devices", boom)
    assert audio.mic_name() is None


def test_start_records_mic_name(monkeypatch):
    monkeypatch.setattr(audio, "find_output_device", lambda s: 3)
    monkeypatch.setattr(sounddevice, "RawOutputStream", lambda **kw: type("S", (), {"start": lambda self: None})())
    monkeypatch.setattr(audio, "mic_name", lambda: "CABLE Output (VB-Audio Virtual Cable)")
    out = AudioOut()
    assert out.start() is True
    assert out.mic == "CABLE Output (VB-Audio Virtual Cable)"
    monkeypatch.setattr(audio, "mic_name", lambda: None)
    out = AudioOut()
    assert out.start() is True
    assert out.mic == audio.MIC_FALLBACK


def test_start_stream_failure_sets_error(monkeypatch):
    monkeypatch.setattr(audio, "find_output_device", lambda s: 3)

    def boom(**kw):
        raise RuntimeError("device busy")

    monkeypatch.setattr(sounddevice, "RawOutputStream", boom)
    out = AudioOut()
    assert out.start() is False
    assert "device busy" in out.error


def test_wasapi_output_allows_format_conversion(monkeypatch):
    devs = [{"name": "CABLE Input", "max_output_channels": 2, "hostapi": 0},
            {"name": "CABLE Input", "max_output_channels": 2, "hostapi": 1}]
    monkeypatch.setattr(sounddevice, "query_devices", lambda i=None, *a, **k: devs if i is None else devs[i])
    monkeypatch.setattr(sounddevice, "query_hostapis",
                        lambda i=None, *a, **k: [{"name": "MME"}, {"name": "Windows WASAPI"}][i])
    made = []
    monkeypatch.setattr(sounddevice, "WasapiSettings", lambda **kw: made.append(kw) or ("wasapi", kw))
    assert audio.wasapi_settings(1) == ("wasapi", {"auto_convert": True})
    assert audio.wasapi_settings(0) is None  # MME converts on its own
    assert audio.wasapi_settings(99) is None  # lookup failure: open without extra settings

    created = {}

    class FakeStream:
        def __init__(self, **kw):
            created.update(kw)

        def start(self):
            pass

    monkeypatch.setattr(sounddevice, "RawOutputStream", FakeStream)
    monkeypatch.setattr(audio, "find_output_device", lambda s: 1)
    assert AudioOut().start() is True
    assert created["extra_settings"] == ("wasapi", {"auto_convert": True})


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
