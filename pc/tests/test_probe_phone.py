import pytest

from phonecam.protocol import AudioPacket
from tools.probe_phone import _Probe, control_message, describe_cameras, parse_stream_spec, resolve_camera, timing_stats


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


HELLO = {"cameras": [
    {"id": "0", "facing": "back", "sizes": [[1920, 1080, 30]],
     "codec_sizes": {"h264": [[1920, 1080, 30]], "hevc": [[1920, 1080, 60], [3840, 2160, 30]]}},
    {"id": "1", "facing": "front", "sizes": [[1280, 720, 30]]},
]}


def test_resolve_camera_matches_id_as_text_and_keeps_hello_value():
    assert resolve_camera(HELLO, "1") == {"cmd": "switch_camera", "id": "1"}
    assert resolve_camera({"cameras": [{"id": 3}]}, "3") == {"cmd": "switch_camera", "id": 3}


def test_resolve_camera_unknown_lists_available():
    with pytest.raises(ValueError, match="available: 0, 1"):
        resolve_camera(HELLO, "9")
    with pytest.raises(ValueError, match="none"):
        resolve_camera(None, "0")


def test_describe_cameras_shows_per_codec_sizes_and_falls_back_to_sizes():
    lines = describe_cameras(HELLO)
    assert lines[0] == ("camera id=0 facing=back  h264: 1920x1080@30; "
                        "hevc: 1920x1080@60, 3840x2160@30")
    assert lines[1] == "camera id=1 facing=front  any: 1280x720@30"
    assert describe_cameras(None) == []


def test_control_message_needs_a_json_object_with_a_command():
    assert control_message('{"cmd":"zoom","ratio":2}') == {"cmd": "zoom", "ratio": 2}
    for bad in ("zoom", "[1]", '{"ratio":2}'):
        with pytest.raises(ValueError):
            control_message(bad)


@pytest.mark.parametrize("video", [True, False])
def test_sound_without_a_picture_is_counted_only_when_no_video_is_expected(video):
    probe = _Probe(video=video)
    probe.on_audio(AudioPacket(pts_us=1, pcm=b"\x01\x00" * 480))
    probe.finish_decoding()
    assert probe.audio_packets == (0 if video else 1)
