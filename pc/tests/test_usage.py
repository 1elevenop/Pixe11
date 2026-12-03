from phonecam.usage import (
    HISTORY_MAX,
    Session,
    UsageTimer,
    format_duration,
    history_from_json,
    history_to_json,
)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make():
    mono, wall = Clock(), Clock()
    wall.t = 1_700_000_000.0
    return UsageTimer(clock=mono, wall=wall), mono, wall


def test_format_duration():
    assert format_duration(0) == "0:00"
    assert format_duration(7.9) == "0:07"
    assert format_duration(754) == "12:34"
    assert format_duration(3723) == "1:02:03"
    assert format_duration(-5) == "0:00"


def test_session_spans_camera_then_mic_and_ends_when_both_stop():
    t, mono, wall = make()
    assert not t.running and t.elapsed() == 0
    assert t.update(False, False) is None and not t.history
    t.update(True, False)
    assert t.running
    mono.t += 30
    t.update(True, True)  # mic joins: still the same session
    mono.t += 30
    t.update(False, True)
    assert t.elapsed() == 60
    mono.t += 15
    s = t.update(False, False)
    assert s == Session(wall.t, 75.0, True, True) and s.kind == "Camera + mic"
    assert t.history == [s] and not t.running


def test_kinds_and_newest_first():
    t, mono, _ = make()
    for cam, mic in ((True, False), (False, True)):
        t.update(cam, mic)
        mono.t += 5
        t.stop()
    assert [s.kind for s in t.history] == ["Mic", "Camera"]


def test_short_blips_are_not_logged():
    t, mono, _ = make()
    t.update(True, False)
    mono.t += 0.5
    assert t.stop() is None and t.history == []
    assert t.stop() is None  # idempotent


def test_history_keeps_the_last_100():
    t, mono, _ = make()
    for _ in range(HISTORY_MAX + 5):
        t.update(True, False)
        mono.t += 2
        t.stop()
    assert len(t.history) == HISTORY_MAX


def test_history_json_round_trip_and_bad_input():
    h = [Session(1.0, 61.25, True, False), Session(2.0, 5.0, False, True)]
    back = history_from_json(history_to_json(h))
    assert [(s.start, s.camera, s.mic) for s in back] == [(1.0, True, False), (2.0, False, True)]
    assert back[0].seconds == 61.2 or back[0].seconds == 61.3
    assert history_from_json("") == [] and history_from_json("not json") == []
    assert history_from_json('{"a": 1}') == []
    assert len(history_from_json('[{"start": 1}, {"start": 1, "seconds": 2, "camera": true, "mic": false}]')) == 1
