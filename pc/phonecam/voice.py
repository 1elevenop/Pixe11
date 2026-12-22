"""Noise removal for the phone's microphone: DeepFilterNet3 on the CPU, 10 ms at a time.

The model looks two frames ahead and the overlap of the frames costs one more, so cleaned sound comes DELAY samples
(30 ms) later. `Cleaner` hides that: its output has the same samples as its input, only later in time.
`VoiceWorker` runs it on its own thread, and passes the normal sound on whenever the cleaner can't keep up or fails.
The model files are made by tools/make_voice_model.py. No Qt here."""
from __future__ import annotations

import collections
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

log = logging.getLogger("phonecam.voice")

FRAME = 480  # 10 ms at 48 kHz
DELAY = 3 * FRAME
MODELS = Path(__file__).parent / "assets" / "voice"

# DeepFilterNet3's settings (libdf). A frame's spectrum has 481 bins; the ERB bands cover them all.
_FFT = 2 * FRAME
_BINS = FRAME + 1
ERB_WIDTHS = (2,) * 13 + (5, 5, 7, 7, 8, 10, 12, 13, 15, 18, 20, 24, 28, 31, 37, 42, 50, 56, 67)
_ERB_STARTS = np.concatenate([[0], np.cumsum(ERB_WIDTHS)[:-1]])
_BAND_OF_BIN = np.repeat(np.arange(len(ERB_WIDTHS)), ERB_WIDTHS)
_DF_BINS = 96  # the lowest bins, which the deep filter rebuilds
_TAPS = 5  # frames the deep filter combines: t-2 .. t+2
_AHEAD = 2
_KEEP = 0.99  # smoothing of the running levels
_WINDOW = np.sin(np.pi / 2 * np.sin(np.pi * (np.arange(_FFT) + 0.5) / _FFT) ** 2).astype(np.float32)


class Features:
    """The spectrum of each frame and what the model wants to know about it."""

    def __init__(self) -> None:
        self._last = np.zeros(FRAME, np.float32)
        self._erb_level = np.linspace(-60, -90, len(ERB_WIDTHS), dtype=np.float32)
        self._bin_level = np.linspace(0.001, 0.0001, _DF_BINS, dtype=np.float32)

    def step(self, frame: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(spectrum, ERB features, features of the deep filter's bins) of the last frame and this one."""
        spec = (np.fft.rfft(np.concatenate([self._last, frame]) * _WINDOW) / _FFT).astype(np.complex64)
        self._last = frame
        power = spec.real ** 2 + spec.imag ** 2
        erb = 10 * np.log10(np.add.reduceat(power, _ERB_STARTS) / ERB_WIDTHS + 1e-10)
        self._erb_level = erb * (1 - _KEEP) + self._erb_level * _KEEP
        low = spec[:_DF_BINS]
        # the floor keeps the division valid: in a long silence the level falls to 0
        self._bin_level = np.maximum(np.abs(low) * (1 - _KEEP) + self._bin_level * _KEEP, 1e-12)
        return spec, (erb - self._erb_level) / 40, low / np.sqrt(self._bin_level)


class Cleaner:
    """Removes noise from 48 kHz mono s16 PCM. Pieces of any size go in; one thread at a time."""

    def __init__(self, folder: Path | None = None) -> None:
        import onnxruntime as ort  # here, not at import: it loads its DLLs

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.log_severity_level = 3
        self._enc, self._erb_dec, self._df_dec = (
            ort.InferenceSession(str((folder or MODELS) / f"{name}.onnx"), options, providers=["CPUExecutionProvider"])
            for name in ("enc", "erb_dec", "df_dec"))
        self._c0_bins = self._run_enc(np.zeros((1, 1, 3, 32), np.float32), np.zeros((1, 2, 3, _DF_BINS), np.float32),
                                      np.zeros((1, 1, 256), np.float32))["c0"].shape[3]
        self.reset()

    def reset(self) -> None:
        """Forget the sound so far."""
        self._features = Features()
        self._erb = np.zeros((1, 1, 3, 32), np.float32)
        self._unit = np.zeros((1, 2, 3, _DF_BINS), np.float32)
        self._c0 = np.zeros((1, 64, 5, self._c0_bins), np.float32)
        state = np.zeros((1, 1, 256), np.float32)
        self._enc_state, self._erb_states, self._df_states = state, [state, state], [state, state]
        self._specs = np.zeros((_TAPS, _BINS), np.complex64)  # the last frames, oldest first
        self._tail = np.zeros(FRAME, np.float32)  # half of the last output frame, for the overlap
        self._waiting = b""  # less than a frame
        self._skip = DELAY  # samples of the start's silence still to leave out
        self._samples_in = self._samples_out = 0

    def process(self, pcm: bytes, strength: float) -> bytes:
        """The cleaned sound that is ready. `strength` 0..1: how much of the noise removal to use."""
        self._samples_in += len(pcm) // 2
        out = self._feed(pcm, strength)
        self._samples_out += len(out) // 2
        return out

    def flush(self, strength: float) -> bytes:
        """The rest of the sound that went in; the cleaner then starts anew."""
        left = self._samples_in - self._samples_out
        out = self._feed(bytes(2 * (DELAY + FRAME)), strength)[:2 * left] if left else b""
        self.reset()
        return out

    def _feed(self, pcm: bytes, strength: float) -> bytes:
        data = self._waiting + pcm
        whole = len(data) // (2 * FRAME) * (2 * FRAME)
        self._waiting = data[whole:]
        if not whole:
            return b""
        frames = np.frombuffer(data[:whole], "<i2").astype(np.float32).reshape(-1, FRAME) / 32768
        out = np.concatenate([self._frame(f, strength) for f in frames])
        skip = min(self._skip, len(out))
        self._skip -= skip
        return np.clip(np.rint(out[skip:] * 32768), -32768, 32767).astype("<i2").tobytes()

    def _run_enc(self, erb: np.ndarray, unit: np.ndarray, state: np.ndarray) -> dict[str, np.ndarray]:
        out = self._enc.run(None, {"feat_erb": erb, "feat_spec": unit, "h0": state})
        return dict(zip([o.name for o in self._enc.get_outputs()], out))

    def _frame(self, frame: np.ndarray, strength: float) -> np.ndarray:
        """The next FRAME samples of output, DELAY behind the input."""
        spec, erb, unit = self._features.step(frame)
        self._specs = np.concatenate([self._specs[1:], spec[None]])
        self._erb = np.concatenate([self._erb[:, :, 1:], erb.astype(np.float32)[None, None, None]], axis=2)
        unit = np.stack([unit.real, unit.imag])[None, :, None].astype(np.float32)
        self._unit = np.concatenate([self._unit[:, :, 1:], unit], axis=2)

        enc = self._run_enc(self._erb, self._unit, self._enc_state)
        self._enc_state = enc["h0_next"]
        mask, *rest = self._erb_dec.run(None, {k: enc[k] for k in ("emb", "e3", "e2", "e1", "e0")}
                                        | {"h0": self._erb_states[0], "h1": self._erb_states[1]})
        self._erb_states = rest[-2:]
        self._c0 = np.concatenate([self._c0[:, :, 1:], enc["c0"]], axis=2)
        coefs, *rest = self._df_dec.run(None, {"emb": enc["emb"], "c0": self._c0,
                                               "h0": self._df_states[0], "h1": self._df_states[1]})
        self._df_states = rest[-2:]

        # the model is _AHEAD frames ahead, so mask and coefficients belong to this frame
        original = self._specs[_TAPS - 1 - _AHEAD]
        clean = original * mask.reshape(-1)[_BAND_OF_BIN]
        taps = coefs.reshape(_DF_BINS, _TAPS, 2)
        clean[:_DF_BINS] = np.sum((taps[..., 0] + 1j * taps[..., 1]).T * self._specs[:, :_DF_BINS], axis=0)
        mixed = strength * clean + (1 - strength) * original

        wave = (np.fft.irfft(mixed, _FFT) * _FFT * _WINDOW).astype(np.float32)
        out = wave[:FRAME] + self._tail
        self._tail = wave[FRAME:]
        return out


class VoiceWorker:
    """Hands the phone's sound to `sink`: as it comes, or cleaned on this worker's thread.

    `push` comes from one thread. `sink` is called with the lock held, which keeps the sound in order; it must be
    quick and must not call back. The normal sound goes on while the model loads, and from the first sample the
    cleaner did not give back when it fails or falls behind."""

    TOO_SLOW_S = 0.2  # sound may wait this long for the cleaner; then the normal sound goes on and it starts anew
    STALLS, STALLS_S = 3, 30.0  # this many of those within so many seconds: the PC is too slow

    def __init__(self, sink: Callable[[bytes], None], cleaner_factory: Callable[[], Cleaner] = Cleaner) -> None:
        self._sink = sink
        self._factory = cleaner_factory
        self._cond = threading.Condition()  # guards everything below
        self._on, self._strength = False, 0.8
        self._active = False  # sound goes through the cleaner
        self._problem = ""
        self._stalls: collections.deque[float] = collections.deque(maxlen=self.STALLS)  # when it fell behind
        self._queue: collections.deque[tuple[float, bytes]] = collections.deque()  # (when it came, sound)
        self._raw = bytearray()  # the normal sound of everything the cleaner took and did not give back yet
        self._run = 0  # changes whenever what the cleaner is working on no longer counts
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._active

    @property
    def problem(self) -> str:
        """Why noise removal is chosen but not running ("" = no problem)."""
        return self._problem

    def set(self, on: bool, strength: float) -> None:
        with self._cond:
            self._on, self._strength = on, strength
            if not on:
                self._problem = ""  # choosing it again tries again
                self._stalls.clear()
            self._cond.notify()

    def push(self, pcm: bytes) -> None:
        with self._cond:
            if self._on and not self._problem and self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="phonecam-voice", daemon=True)
                self._thread.start()
            if self._active:
                self._raw += pcm
                now = time.monotonic()
                self._queue.append((now, pcm))
                if now - self._queue[0][0] > self.TOO_SLOW_S:
                    self._fell_behind(now)
                self._cond.notify()
            else:
                self._sink(pcm)

    def reset(self) -> None:
        """A new connection: drop the sound still waiting, and try again after a problem."""
        with self._cond:
            self._raw.clear()
            self._pass_on()
            self._problem = ""
            self._stalls.clear()
            self._cond.notify()

    def stop(self) -> None:
        with self._cond:
            thread, self._thread = self._thread, None
            self._raw.clear()
            self._pass_on()
            self._cond.notify()
        if thread is not None:
            thread.join(timeout=2.0)

    # -- with the lock held --

    def _pass_on(self) -> None:
        """From here on the normal sound, without a gap."""
        if self._raw:
            self._sink(bytes(self._raw))
            self._raw.clear()
        self._queue.clear()
        self._active = False
        self._run += 1

    def _fell_behind(self, now: float) -> None:
        self._stalls.append(now)
        if len(self._stalls) == self.STALLS and now - self._stalls[0] < self.STALLS_S:
            self._fail("this PC is too slow")
        else:  # a busy moment, or a lot of sound at once after a Wi-Fi stall
            log.info("noise removal fell behind; starting it again")
            self._pass_on()

    def _fail(self, reason: str) -> None:
        log.warning("noise removal stopped: %s", reason)
        self._problem = f"Noise removal stopped: {reason}"
        self._pass_on()

    # -- worker thread --

    def _loop(self) -> None:
        me, cleaner = threading.current_thread(), None

        def work() -> bool:
            return self._active and (bool(self._queue) or not self._on)

        def wanted() -> bool:
            return self._on and not self._active and not self._problem

        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._thread is not me or work() or wanted())
                if self._thread is not me:
                    return
                run, strength, active = self._run, self._strength, self._active
                pcm = self._queue[0][1] if self._queue else None  # stays there until it is done: its age counts
            try:
                if not active:
                    cleaner = cleaner or self._factory()
                    cleaner.reset()
                elif pcm is not None:
                    out = cleaner.process(pcm, strength)
                else:
                    out = cleaner.flush(strength)
            except Exception:
                log.exception("noise removal")
                cleaner = None
                with self._cond:
                    if run == self._run and self._thread is me:
                        self._fail("the model failed" if active else "the model can't be opened")
                continue
            with self._cond:
                if run != self._run or self._thread is not me:
                    continue
                if not active:
                    self._active = self._on
                    continue
                del self._raw[:len(out)]
                if out:
                    self._sink(out)
                if pcm is not None:
                    self._queue.popleft()
                else:
                    self._pass_on()
