# Voice Noise Removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Card 02 can remove noise from the phone's microphone before VB-Cable and recordings, on every PC.

**Architecture:** `voice.py` (no Qt) holds the frame-by-frame DeepFilterNet3 cleaner and a worker thread. `Pipeline.on_audio` sends sound through it; the worker hands the result to `AudioOut` and the recorder. Card 02 and QSettings hold the choice.

**Tech Stack:** Python 3.14, numpy, ONNX Runtime (already shipped), PySide6. `onnx` only in a tool, never in the app.

**Spec:** `docs/superpowers/specs/2026-12-22-voice-noise-removal-design.md`

## Global Constraints

- Sound is 48 kHz mono s16le; a frame is 480 samples; the delay is 1440 samples (30 ms).
- Off by default. Settings: `audio/voice` (`"off"` | `"noise"`), `audio/voice_strength` (int 0-100, default 80).
- Off means untouched: the same bytes, on the same thread, as today.
- Too slow = more than 200 ms waiting. Then, and after any error, the normal sound goes through.
- CPU provider only, `intra_op_num_threads = 1`. ONNX Runtime is imported on the voice thread, never at app start.
- No new app dependency, no protocol change, no phone change. Colours and spacing only from `theme.py`.
- Texts: "Voice", "Off", "Noise removal", "Strength", "Noise removal stopped: this PC is too slow", "Noise removal stopped: <reason>".

## Review Focus

1. Sound arrives in pieces that are not 480 samples: nothing lost or doubled (Task 2).
2. The phone reconnects or stops sending: no old sound comes out later (Task 3).
3. Voice is switched during a recording: sound and picture stay in sync (Tasks 2 and 3).
4. Digital silence, or very loud sound: no NaN, no wrap-around clicks (Task 2).
5. The model files are missing or broken: the voice is still heard and card 02 says why (Tasks 3 and 4).

---

### Task 1: The model files

**Files:**
- Create: `pc/tools/make_voice_model.py`, `pc/phonecam/assets/voice/{enc,erb_dec,df_dec}.onnx`, `pc/phonecam/assets/voice/LICENSE-MIT`
- Modify: `THIRD-PARTY-NOTICES.md` (section "Voice model (bundled)": DeepFilterNet3, Hendrik Schröter, MIT or Apache-2.0, https://github.com/Rikorose/DeepFilterNet, "changed: states exposed")
- Test: `pc/tests/test_voice.py`

**Interfaces:**
- Produces: `enc` in `feat_erb [1,1,3,32]`, `feat_spec [1,2,3,96]`, `h0`; out `e0 e1 e2 e3 emb c0 lsnr` + 1 state (last). `erb_dec` in `emb e3 e2 e1 e0 h0 h1`; out `m [1,1,1,32]` first + 2 states (last two). `df_dec` in `emb`, `c0 [1,64,5,F]`, `h0 h1`; out `coefs [1,1,96,10]` first + 2 states (last two). States are float32 `[1,1,256]`.

- [ ] **Step 1: Failing test** `test_model_files_run_one_frame_and_return_states`: opens the three files from `phonecam/assets/voice` with zeros in the shapes above and asserts the output shapes above. Run `uv run python -m pytest -q tests/test_voice.py`. Expected: FAIL, file not found.
- [ ] **Step 2: Write the tool** (`uv run --with onnx python tools/make_voice_model.py`): download the official files from a pinned Hugging Face revision and check SHA-256: enc `7c5399d3da8a50ebef1c1a0ae421b33376aa5e45d0e92df16da7e83c9c131916`, erb_dec `ab669a1d10afe20911728b33053a452071042317a90581092b325da7b2f9d895`, df_dec `23114ce3b0f6464b763ee62f7bb8aab6b2a129a21eabd5bcfe59413db05f278a`. Then in each graph: remove every `Pad` node (its users take its input); set input 5 of the k-th `GRU` to a new graph input `h<k>`; make its second output a graph output; clear `value_info`.
- [ ] **Step 3: The tool compares** original and result on 200 random frames (enc history: 2 zero frames in front; `c0` history: 4 zero frames in front) and exits 1 when a difference is above 1e-4. Run it. Expected: "largest difference" below 1e-5, three files of 8.6 MB together.
- [ ] **Step 4:** Run the test. Expected: PASS. Commit "Voice: the noise removal model, frame by frame".

### Task 2: The cleaner

**Files:**
- Create: `pc/phonecam/voice.py`, `pc/tests/data/voice_reference.npz`
- Test: `pc/tests/test_voice.py`

**Interfaces:**
- Consumes: Task 1's files.
- Produces: `FRAME = 480`, `DELAY = 1440`; `class Cleaner: __init__(folder: Path | None = None)`, `process(pcm: bytes, strength: float) -> bytes` (strength 0..1), `flush(strength: float) -> bytes`. All output of `process` plus `flush` together has exactly as many samples as the input, at the same positions.

The arithmetic (DeepFilterNet's libdf), per frame `i`:

- `X[i] = rfft(window * [previous 480 | new 480]) / 960`, `window[n] = sin(pi/2 * sin^2(pi * (n + 0.5) / 960))`.
- 32 ERB bands: widths from libdf's `erb_fb(48000, 960, 32, min_nb_freqs=2)`, 481 bins together; keep them as a constant tuple.
- `feat_erb = (d - mean) / 40`, with `d = 10 * log10(band mean of |X|^2 + 1e-10)` and `mean = d * (1 - a) + mean * a`; start `linspace(-60, -90, 32)`.
- `feat_spec = X[:96] / sqrt(u)`, with `u = |X[:96]| * (1 - a) + u * a`; start `linspace(0.001, 0.0001, 96)`; real and imaginary parts are the 2 channels.
- `a = 0.99` (libdf's rounding of `exp(-480 / 48000 / 1)`); the reference below proves it.
- The models run on features `i-2..i`; mask and coefs belong to frame `t = i - 2`.
- Bins 96 and up: `X[t] * mask` (each band's gain on its bins). Bins 0-95: `sum over k = 0..4 of coef[k] * X[t - 2 + k]`, complex, coef = 5 x (real, imaginary).
- Inverse: `irfft(Y) * 960 * window`, overlap-add with the previous half.

- [ ] **Step 1: Make the reference** in the scratch folder with Python 3.11 and `DeepFilterLib==0.5.6`: 60 frames of a fixed tone + noise signal, saved as `pcm`, `erb_widths`, `spec`, `feat_erb`, `feat_spec` (float32, under 700 KB). Record the exact commands in the test's docstring.
- [ ] **Step 2: Failing tests**
  - `test_features_match_libdf`: `spec`, `feat_erb`, `feat_spec` within 1e-4 of the reference.
  - `test_output_has_every_sample_in_place`: a quiet click track through a cleaner with strength 0 equals the input within 1 code value, for pieces of 1, 333, 480, 960 and 5000 samples.
  - `test_noise_goes_and_voice_stays`: a synthetic voice (harmonics of 140 Hz with a 4 Hz syllable envelope) plus white noise at 10 dB SNR, 3 s, strength 1: the noise in the last pause falls by at least 15 dB, and the voice level stays within 3 dB.
  - `test_silence_and_full_scale_stay_valid`: 1 s of zeros gives zeros; full-scale square wave gives int16 values without wrap-around (sign equals the input's for strength 0).
- [ ] **Step 3: Implement** `Cleaner`; clip to int16 at the end; float32 throughout. Run. Expected: PASS.
- [ ] **Step 4: Measure** 10 s of sound. Expected: below 2 ms per frame here. Commit "Voice: clean 10 ms frames with DeepFilterNet3".

If the synthetic voice is not treated as speech by the model, use a public-domain speech clip instead and note its source; do not lower the 15 dB limit.

### Task 3: The worker, and the pipeline

**Files:**
- Modify: `pc/phonecam/voice.py`, `pc/phonecam/pipeline.py` (`on_audio`, `connect`, `disconnect`, stats)
- Test: `pc/tests/test_voice.py`, `pc/tests/test_pipeline.py`

**Interfaces:**
- Consumes: `Cleaner`.
- Produces: `class VoiceWorker: __init__(sink: Callable[[bytes], None], cleaner_factory=Cleaner)`, `set(on: bool, strength: float)`, `push(pcm: bytes)`, `reset()`, `stop()`, property `problem: str` (`""` or one of the texts). `Pipeline.set_voice(on: bool, strength: float)`; stats key `voice_problem`.

- [ ] **Step 1: Failing tests** with a fake cleaner:
  - `test_off_passes_the_same_bytes_on_the_callers_thread`
  - `test_on_cleans_on_its_own_thread_in_order`
  - `test_too_slow_falls_back_to_the_normal_sound` (a cleaner that blocks: after 200 ms of waiting sound, `problem` is "Noise removal stopped: this PC is too slow" and no later piece is lost)
  - `test_an_error_falls_back_and_says_why` (the piece that failed is passed on uncleaned)
  - `test_switching_keeps_every_sample` (off -> on -> off: samples out = samples in, in order)
  - `test_reset_drops_waiting_sound`
  - in `test_pipeline.py`: `test_cleaned_sound_reaches_the_cable_and_the_recorder`, `test_reconnect_tries_noise_removal_again`
- [ ] **Step 2: Implement.** One lock and condition; the thread starts at the first `set(True, ...)`. Turning off hands the waiting sound and the cleaner's `flush` to the sink before new sound passes. `Pipeline.connect` calls `reset()` and clears `problem`; `disconnect` calls `stop()`.
- [ ] **Step 3:** Run `tests/test_voice.py tests/test_pipeline.py`. Expected: PASS. Commit "Voice: clean the phone's sound on its own thread".

### Task 4: Card 02

**Files:**
- Modify: `pc/phonecam/controls.py` (after `mic_check`), `pc/phonecam/ui.py` (restore, save, `set_voice`, `voice_problem` from stats)
- Test: `pc/tests/test_ui.py`

**Interfaces:**
- Consumes: `Pipeline.set_voice`, stats `voice_problem`.
- Produces: `ControlPanel.voice_combo`, `voice_strength` (`SliderRow`), `voice_hint`, signal `voice_changed(str, int)`, `set_voice_problem(text: str)`.

- [ ] **Step 1: Failing tests** `test_voice_is_off_by_default_and_remembered`, `test_strength_is_usable_only_with_noise_removal_and_the_mic`, `test_voice_problem_is_shown_and_cleared`. Run with `-k voice`. Expected: FAIL.
- [ ] **Step 2: Implement.** Voice is greyed out while "Phone microphone" is off. The hint line is hidden when empty.
- [ ] **Step 3:** Run `-k "voice or mic"`. Expected: PASS. Commit "Card 02: Voice and Strength".

### Task 5: Package, docs, and proof

**Files:**
- Modify: `README.md` (feature table), `ROADMAP.md`, `CLAUDE.md` and `AGENTS.md` (PC architecture: one paragraph on `voice.py`)

- [ ] **Step 1:** Check that `phonecam.spec` already takes `phonecam/assets` with the new folder. No change expected.
- [ ] **Step 2:** `ROADMAP.md`: the CPU engine and card 02 ✅ as built; ❌ stay: real clips with fan, keyboard and echo on the user's PC; one filter (phone) against two; load on a slower PC; the NVIDIA comparison and licence.
- [ ] **Step 3:** Take a screenshot of card 02 and look at it. Push; the Windows CI run must be green. Update the pull request text. Commit "Docs: noise removal".

## What only the user can check

1. Fan and keyboard: record 20 s with Voice off and on, and compare.
2. A real call with 80 % strength: does the voice sound natural?
3. Lips and sound in sync in a recording and in Zoom (the call hears the sound 30 ms later).
