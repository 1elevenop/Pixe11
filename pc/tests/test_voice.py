"""Noise removal for the phone's microphone (phonecam/voice.py)."""
from __future__ import annotations

import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

MODELS = Path(__file__).parents[1] / "phonecam" / "assets" / "voice"


def test_model_files_run_one_frame_and_return_states():
    ort = pytest.importorskip("onnxruntime")

    def run(name, **inputs):
        session = ort.InferenceSession(str(MODELS / f"{name}.onnx"), providers=["CPUExecutionProvider"])
        assert {i.name for i in session.get_inputs()} == set(inputs)
        out = session.run(None, {k: np.zeros(shape, np.float32) for k, shape in inputs.items()})
        return dict(zip([o.name for o in session.get_outputs()], out)), [o.shape for o in out]

    state = (1, 1, 256)
    enc, shapes = run("enc", feat_erb=(1, 1, 3, 32), feat_spec=(1, 2, 3, 96), h0=state)
    assert list(enc)[:7] == ["e0", "e1", "e2", "e3", "emb", "c0", "lsnr"]
    assert shapes[7:] == [state]
    assert enc["emb"].shape == (1, 1, 512)
    _, shapes = run("erb_dec", **{k: enc[k].shape for k in ("emb", "e3", "e2", "e1", "e0")}, h0=state, h1=state)
    assert shapes[0] == (1, 1, 1, 32) and shapes[-2:] == [state, state]
    c0 = enc["c0"].shape
    _, shapes = run("df_dec", emb=(1, 1, 512), c0=(1, 64, 5, c0[3]), h0=state, h1=state)
    assert shapes[0] == (1, 1, 96, 10) and shapes[-2:] == [state, state]


# -- the cleaner -----------------------------------------------------------------------------------

REFERENCE = Path(__file__).parent / "data" / "voice_reference.npz"
RATE = 48000


@pytest.fixture(scope="module")
def cleaner_class():
    pytest.importorskip("onnxruntime")
    from phonecam.voice import Cleaner
    return Cleaner


def clean(cleaner, x: np.ndarray, strength: float, piece: int = 480) -> np.ndarray:
    pcm = x.astype("<i2").tobytes()
    out = [cleaner.process(pcm[i:i + 2 * piece], strength) for i in range(0, len(pcm), 2 * piece)]
    return np.frombuffer(b"".join(out) + cleaner.flush(strength), "<i2")


def db(x: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(np.square(x.astype(np.float64))) + 1e-9))


def test_features_match_libdf():
    """voice_reference.npz was made with DeepFilterNet's own library: Python 3.11, DeepFilterLib 0.5.6,
    df = DF(sr=48000, fft_size=960, hop_size=480, nb_bands=32, min_nb_erb_freqs=2); spec = df.analysis(pcm / 32768);
    feat_erb = erb_norm(erb(spec, df.erb_widths()), 0.99); feat_spec = unit_norm(spec[..., :96], 0.99)."""
    from phonecam import voice
    ref = np.load(REFERENCE)
    assert voice.ERB_WIDTHS == tuple(ref["erb_widths"])
    features = voice.Features()
    x = ref["pcm"].astype(np.float32) / 32768
    for i, frame in enumerate(x.reshape(-1, voice.FRAME)):
        spec, erb, unit = features.step(frame)
        np.testing.assert_allclose(spec, ref["spec"][i], atol=1e-4)
        np.testing.assert_allclose(erb, ref["feat_erb"][i], atol=1e-4)
        np.testing.assert_allclose(unit, ref["feat_spec"][i], atol=1e-4)


def test_features_stay_valid_after_minutes_of_silence():
    from phonecam import voice
    features = voice.Features()
    silence = np.zeros(voice.FRAME, np.float32)
    with np.errstate(all="raise", under="ignore"):
        for _ in range(12000):  # two minutes: longer than the running level takes to reach 0
            _, erb, unit = features.step(silence)
    assert np.isfinite(erb).all() and np.isfinite(unit).all()


@pytest.mark.parametrize("piece", [1, 333, 480, 960, 5000])
def test_output_has_every_sample_in_place(cleaner_class, piece):
    n = 1201 if piece == 1 else 10007  # not a whole number of frames
    x = np.zeros(n, np.int16)
    x[100::701] = 9000
    x[n - 1] = -5000
    out = clean(cleaner_class(), x, 0.0, piece)
    assert len(out) == n
    assert np.abs(out.astype(int) - x).max() <= 1


def test_a_cleaner_can_be_used_again_after_flush(cleaner_class):
    cleaner = cleaner_class()
    x = np.random.default_rng(3).integers(-3000, 3000, 5000).astype(np.int16)
    first = clean(cleaner, x, 1.0)
    np.testing.assert_array_equal(clean(cleaner, x, 1.0), first)
    assert cleaner.flush(1.0) == b""


def speech() -> np.ndarray:
    """Real speech at 48 kHz: clip LJ001-0002 of the LJ Speech dataset (public domain, a LibriVox recording)."""
    with wave.open(str(REFERENCE.with_name("LJ001-0002.wav"))) as f:
        x, rate = np.frombuffer(f.readframes(f.getnframes()), "<i2"), f.getframerate()
    at = np.arange(len(x) * RATE // rate) * rate / RATE
    return np.interp(at, np.arange(len(x)), x)


def test_noise_goes_and_voice_stays(cleaner_class):
    voice = np.pad(speech(), (RATE // 2, RATE))  # noise alone before and after the words
    t = np.arange(len(voice)) / RATE
    noise = np.random.default_rng(5).normal(size=len(voice))
    noise *= np.sqrt(np.mean(speech() ** 2) / 10) / np.std(noise)  # 10 dB below the voice
    out = clean(cleaner_class(), np.round(voice + noise), 1.0)
    pause, loud = t > t[-1] - 0.5, np.abs(voice) > 1000
    assert db(noise[pause]) - db(out[pause]) > 15
    assert abs(db(out[loud]) - db(voice[loud])) < 3
    before, after = db((voice + noise - voice)[loud]), db((out - voice)[loud])
    assert before - after > 3, "the words themselves are closer to the clean recording"


def test_silence_and_full_scale_stay_valid(cleaner_class):
    assert not clean(cleaner_class(), np.zeros(RATE, np.int16), 1.0).any()
    square = np.where(np.arange(RATE // 2) // 100 % 2, 32767, -32768).astype(np.int16)
    out = clean(cleaner_class(), square, 0.0)
    assert (np.sign(out) == np.sign(square)).all()  # clipped, never wrapped around


# -- the worker ------------------------------------------------------------------------------------

def piece(n: int, samples: int = 480) -> bytes:
    return np.full(samples, n, np.int16).tobytes()


class FakeCleaner:
    """Marks cleaned sound by its sign and keeps one 10 ms piece back, as the real one keeps its delay."""

    def __init__(self):
        self.kept = b""
        self.gate = threading.Event()
        self.gate.set()
        self.error: Exception | None = None

    def reset(self):
        self.kept = b""

    def process(self, pcm, strength):
        self.gate.wait(5)
        if self.error:
            raise self.error
        data = self.kept + pcm
        self.kept = data[-960:]
        return (-np.frombuffer(data[:-960], np.int16)).tobytes()

    def flush(self, strength):
        out, self.kept = (-np.frombuffer(self.kept, np.int16)).tobytes(), b""
        return out


class Heard:
    def __init__(self):
        self.pcm, self.threads = b"", set()

    def __call__(self, pcm):
        self.pcm += pcm
        self.threads.add(threading.current_thread())

    @property
    def pieces(self) -> list[int]:
        """The number of each 10 ms piece heard; below 0 = cleaned."""
        return [int(v) for v in np.frombuffer(self.pcm, np.int16)[::480]]


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.005)
    return cond()


@pytest.fixture
def worker():
    from phonecam.voice import VoiceWorker
    made = []

    def make(factory):
        heard = Heard()
        w = VoiceWorker(heard, factory)
        made.append(w)
        return w, heard

    yield make
    for w in made:
        w.stop()


def started(make, cleaner):
    """A worker whose cleaner is running; pieces heard until then are 1s."""
    w, heard = make(lambda: cleaner)
    w.set(True, 0.8)
    w.push(piece(1))
    assert wait_for(lambda: w.active)
    heard.pcm = b""
    heard.threads.clear()
    return w, heard


def test_off_passes_the_same_bytes_on_the_callers_thread(worker):
    made = []
    w, heard = worker(lambda: made.append(1))
    w.push(b"\x01\x02\x03\x04")
    assert heard.pcm == b"\x01\x02\x03\x04" and heard.threads == {threading.current_thread()}
    assert not made


def test_the_model_loads_while_the_normal_sound_goes_on(worker):
    gate, cleaner = threading.Event(), FakeCleaner()
    w, heard = worker(lambda: gate.wait(5) and cleaner)
    w.set(True, 0.8)
    for n in (1, 2, 3):
        w.push(piece(n))
    assert heard.pieces == [1, 2, 3]
    gate.set()
    assert wait_for(lambda: w.active)


def test_on_cleans_on_its_own_thread_in_order(worker):
    w, heard = started(worker, FakeCleaner())
    for n in range(1, 21):
        w.push(piece(n))
    assert wait_for(lambda: len(heard.pieces) == 19)
    assert heard.pieces == [-n for n in range(1, 20)]
    assert threading.current_thread() not in heard.threads


def test_one_stall_passes_the_normal_sound_on_and_cleaning_resumes(worker):
    cleaner = FakeCleaner()
    w, heard = started(worker, cleaner)
    w.push(piece(1))
    w.push(piece(2))
    assert wait_for(lambda: heard.pieces == [-1])
    cleaner.gate.clear()  # stuck from here on
    w.push(piece(3))
    time.sleep(0.25)
    w.push(piece(4))
    w.push(piece(5))
    assert heard.pieces == [-1, 2, 3, 4, 5]
    assert w.problem == ""
    cleaner.gate.set()
    assert wait_for(lambda: w.active)
    assert heard.pieces == [-1, 2, 3, 4, 5]  # its late result is not heard
    w.push(piece(6))
    w.push(piece(7))
    assert wait_for(lambda: heard.pieces == [-1, 2, 3, 4, 5, -6])


def test_a_pc_that_is_always_too_slow_stops_and_says_so(worker):
    cleaner = FakeCleaner()
    work = cleaner.process
    cleaner.process = lambda pcm, strength: (time.sleep(0.03), work(pcm, strength))[1]  # 3 x real time
    w, heard = started(worker, cleaner)
    n = 0
    while not w.problem and n < 500:
        n += 1
        w.push(piece(n))
        time.sleep(0.01)
    assert w.problem == "Noise removal stopped: this PC is too slow"
    assert [abs(v) for v in heard.pieces] == list(range(1, n + 1))  # and every piece was heard
    assert not w.active


def test_a_long_burst_with_real_work_does_not_stop_it(worker):
    cleaner = FakeCleaner()
    work = cleaner.process
    cleaner.process = lambda pcm, strength: (time.sleep(0.003), work(pcm, strength))[1]
    w, heard = started(worker, cleaner)
    for n in range(1, 251):  # 2.5 seconds at once
        w.push(piece(n))
    time.sleep(0.25)
    w.push(piece(251))  # the burst is still being cleaned
    assert w.problem == ""
    assert wait_for(lambda: w.active)
    assert [abs(v) for v in heard.pieces] == list(range(1, 252))


def test_a_burst_after_a_network_stall_is_not_too_slow(worker):
    w, heard = started(worker, FakeCleaner())
    for n in range(1, 101):  # one second at once
        w.push(piece(n))
    assert wait_for(lambda: len(heard.pieces) == 99)
    assert w.problem == ""


def test_an_error_falls_back_and_says_why(worker):
    cleaner = FakeCleaner()
    w, heard = started(worker, cleaner)
    w.push(piece(1))
    w.push(piece(2))
    assert wait_for(lambda: heard.pieces == [-1])
    cleaner.error = RuntimeError("boom")
    w.push(piece(3))
    assert wait_for(lambda: w.problem)
    w.push(piece(4))
    assert heard.pieces == [-1, 2, 3, 4]
    assert w.problem == "Noise removal stopped: the model failed"


def test_a_missing_model_is_reported_and_the_sound_goes_on(worker, tmp_path):
    pytest.importorskip("onnxruntime")
    from phonecam.voice import Cleaner
    w, heard = worker(lambda: Cleaner(tmp_path))
    w.set(True, 0.8)
    w.push(piece(1))
    assert wait_for(lambda: w.problem)
    w.push(piece(2))
    assert heard.pieces == [1, 2]
    assert w.problem == "Noise removal stopped: the model can't be opened"


def test_choosing_it_again_tries_again(worker):
    cleaner = FakeCleaner()
    cleaner.error = RuntimeError("boom")
    w, heard = started(worker, cleaner)
    w.push(piece(1))
    assert wait_for(lambda: w.problem)
    cleaner.error = None
    w.set(True, 0.5)  # only the strength moved: still off
    w.push(piece(2))
    assert w.problem and not w.active
    w.set(False, 0.5)
    assert w.problem == ""
    w.set(True, 0.5)
    w.push(piece(3))
    assert wait_for(lambda: w.active)


def test_switching_keeps_every_sample(worker):
    w, heard = started(worker, FakeCleaner())
    for n in range(1, 11):
        w.push(piece(n))
    w.set(False, 0.8)
    for n in range(11, 16):
        w.push(piece(n))
    assert wait_for(lambda: not w.active)
    w.push(piece(16))
    assert [abs(n) for n in heard.pieces] == list(range(1, 17))
    assert heard.pieces[0] == -1 and heard.pieces[-1] == 16


def test_reset_drops_waiting_sound(worker):
    cleaner = FakeCleaner()
    w, heard = started(worker, cleaner)
    cleaner.gate.clear()
    w.push(piece(1))
    w.push(piece(2))
    w.reset()
    cleaner.gate.set()
    w.push(piece(7))
    assert wait_for(lambda: w.active)
    w.push(piece(8))
    w.push(piece(9))
    assert wait_for(lambda: -8 in heard.pieces)
    assert heard.pieces == [7, -8]


def test_stop_ends_the_thread_and_it_can_start_again(worker):
    w, heard = started(worker, FakeCleaner())
    w.stop()
    assert not [t for t in threading.enumerate() if t.name == "phonecam-voice"]
    w.push(piece(1))
    assert wait_for(lambda: w.active)
