"""Noise removal for the phone's microphone (phonecam/voice.py)."""
from __future__ import annotations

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
