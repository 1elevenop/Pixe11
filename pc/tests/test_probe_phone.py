import pytest

from tools.probe_phone import parse_stream_spec, timing_stats


def test_parse_stream_spec_full():
    assert parse_stream_spec("3840x2160@30:35000:hevc") == {
        "cmd": "stream", "width": 3840, "height": 2160, "fps": 30, "bitrate_kbps": 35000, "codec": "hevc"}


def test_parse_stream_spec_codec_defaults_to_h264():
    assert parse_stream_spec("1920x1080@30:8000")["codec"] == "h264"


@pytest.mark.parametrize("bad", ["1920x1080", "1920x1080@30", "axb@30:8000", "1920x1080@30:8000:vp9"])
def test_parse_stream_spec_rejects_garbage(bad):
    with pytest.raises(ValueError):
        parse_stream_spec(bad)


def test_timing_stats_steady_stream_has_no_jitter_or_growth():
    # 30 fps, every frame arrives exactly 40 ms after capture
    samples = [(i * 33_333, 100.0 + i * 0.033333 + 0.040) for i in range(300)]
    s = timing_stats(samples)
    assert s["n"] == 300
    assert s["jitter_p95_ms"] == pytest.approx(0.0, abs=0.01)
    assert s["growth_ms_per_min"] == pytest.approx(0.0, abs=0.01)
    assert s["gap_max_ms"] == pytest.approx(33.3, abs=0.1)


def test_timing_stats_detects_queue_growth():
    # each frame arrives 1 ms later than the previous one relative to its pts; frames arrive every
    # 34.333 ms, so the offset grows 1 ms per 34.333 ms of receive time
    samples = [(i * 33_333, i * 0.033333 + i * 0.001) for i in range(300)]
    s = timing_stats(samples)
    assert s["growth_ms_per_min"] == pytest.approx(60_000 / 34.333, rel=0.01)
    assert s["jitter_max_ms"] == pytest.approx(299, abs=0.5)


def test_timing_stats_one_late_frame():
    samples = [(i * 33_333, i * 0.033333) for i in range(100)]
    samples[50] = (samples[50][0], samples[50][1] + 0.120)  # one frame 120 ms late (Wi-Fi hiccup)
    s = timing_stats(samples)
    assert s["jitter_max_ms"] == pytest.approx(120, abs=0.5)
    assert s["jitter_p50_ms"] == pytest.approx(0.0, abs=0.5)


def test_timing_stats_too_few_samples():
    assert timing_stats([(0, 0.0)]) is None
