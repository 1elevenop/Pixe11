# Noise removal for the phone microphone: design

Approved 2026-12-22. Roadmap: "Voice effects for the phone mic".

## Why

On a call, people should hear the user's voice, not the fan or the keyboard. It must work the same with and without an
NVIDIA card.

## Goals

- Card 02 gets **Voice** (Off / Noise removal) and **Strength** (0-100 %, default 80). Off by default; both are remembered.
- VB-Cable and recordings get the same cleaned sound.
- The voice is never lost: when the cleaner fails or is too slow, the normal sound goes through and card 02 says why.
- Picture and sound stay in sync in recordings.

## Not in this version

- NVIDIA Maxine and "Noise + echo removal". They come only if a comparison on the user's RTX 3080 Ti shows a clear gain
  and NVIDIA's licence lets us ship them.
- Any change on the phone. Android's own voice mode and noise filter stay on; whether two filters sound worse than one
  is checked with real clips.
- Webcam and file sources: they have no sound path in Pixe11.

## Approaches

| Approach | For | Against |
|---|---|---|
| **DeepFilterNet3 for every PC (picked)** | one sound, one thing to test, MIT/Apache-2.0, runs in the ONNX Runtime we ship | 30 ms delay; little help against echo |
| NVIDIA Maxine first (roadmap's old order) | also removes echo | RTX only, separate models, licence to ship not confirmed; still needs a second engine for other PCs |
| RNNoise | very light, 10 ms | noise only, clearly weaker model, one more native package |

## Facts measured on 2026-12-22 (throwaway test, Linux, one thread)

- DeepFilterNet3's official ONNX export is three files, 8.6 MB together. They keep no memory between calls, so they only
  suit whole files. Exposing the five GRU states and replacing three time paddings by a short history makes them run
  frame by frame, with the same output as the original (largest difference 1.2e-6 over 200 random frames).
- 0.80 ms per 10 ms frame (median), 1.01 ms (99 %), without the STFT around it.
- A ready "streaming" export on Hugging Face (penta2himajin) pads that history with zeros, so it is not the same model.

## How it works

```
network thread ── pcm ──> queue ──> voice thread: 480-sample frames ──> VB-Cable
                                    STFT -> features -> 3 models         └──> recording
                                    -> mask + deep filter -> inverse STFT
```

- Delay: 10 ms (overlap of the STFT) + 20 ms (the model looks two frames ahead) = 30 ms, 1440 samples.
- The output is aligned by sample count: the first 1440 output samples (silence) are left out when cleaning starts, and
  the tail is flushed when it ends. So the recorder, which places sound by its sample count, stays in sync.
- Strength mixes the untouched sound back in at the same time position: `out = s * clean + (1 - s) * original`.
- Behind: sound waited more than 200 ms for the cleaner. The normal sound goes on and the cleaner starts again. Three
  times within 30 s means too slow. Failure: any exception. Both switch to the normal sound until the user
  picks Voice again, or connects again.

## My calls (not discussed)

- **The model ships inside the app** instead of a download on first use: 8.6 MB is small, and it then works offline.
- CPU only. The GPU is busy with the video effects, and one frame costs under 1 ms.
- The model files are made by a script from pinned downloads, so anyone can check them.
