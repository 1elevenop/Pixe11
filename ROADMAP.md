# Pixe11 roadmap

The live plan: ✅ done · ❌ not done · ➖ dropped. Update the marks, and add new items and measured numbers, in the
same change as the work. Every step and measurement up to 2026-12-16 is in `docs/roadmap-history.md` (§ numbers
below point there).

## Open

**Needs the phones**
- ❌ **Battery saving with the mic off** (§8 B; the feature itself is built, checked on the Redmi): 30 min of
  1080p30 with and without the mic on the S25 Ultra and the Redmi, battery charged and unplugged. "Without the mic"
  means the phone's own Microphone switch (card 02 "Send to PC", STATUS `audio:false`), not the PC's
  `mic{on:false}`, which only sends silence. The S25 reports `current now` (uA) and voltage in `dumpsys battery`;
  its charge counter moves in 1% steps, so sample the current every few seconds

**Needs a decision from you**
- ❌ Keep or remove `docs/superpowers/` and `CLAUDE.md` in the public repo (it is already public; removing them now
  doesn't take them out of the history)

**USB cable mode** (requested 2026-12-16; today USB works only by hand: `adb forward tcp:4747 tcp:4747` in a terminal,
then connect to 127.0.0.1, which needs adb and USB debugging)
- ❌ A "USB" choice in PC card 01 next to Wi-Fi: plug the phone in, press Start on it, and the PC finds it and
  connects, with no Wi-Fi, no typed address and no terminal. Same protocol over the cable (TCP 4747), so the phone
  side barely changes; the stream is also private over USB (nothing on the LAN)
- ❌ Route 1, USB tethering (no developer mode): the phone's own "USB tethering" makes a small network over the cable;
  the phone app shows that address and advertises it over mDNS, and the PC lists it as "<phone> (USB)". Check it
  works with the phone's Wi-Fi off and on Windows without extra drivers (RNDIS)
- ❌ Route 2, adb (for phones where tethering is blocked): the PC runs `adb forward` itself when it sees a phone with
  USB debugging allowed, and explains the one-time steps when it isn't. Check whether adb (platform-tools) may be
  bundled in `Pixe11-windows.zip` or must be downloaded on first use
- ❌ Measure against Wi-Fi on both phones: delay, jitter, 1080p60 and 4K30 bitrates; and whether the phone charges
  while streaming over the cable
- ❌ README (quick start, troubleshooting), phone card 01 hint, tests

**Voice effects for the phone mic** (§5; on the PC, between the phone audio (48 kHz mono) and VB-Cable)
- ❌ NVIDIA GPU: NVIDIA Maxine Audio Effects SDK. Find which effects ship (noise removal, dereverb, studio voice) and
  which GPUs it needs; check whether its runtime and models may be bundled and how big they are; hook it in (Python
  binding or a small native DLL), measure the delay, keep audio and video in sync; test fan, keyboard and echo
- ❌ Without an NVIDIA GPU: a CPU fallback (RNNoise: light, noise only; DeepFilterNet: better, heavier), licences
  checked against MIT/GPL; picked automatically, the status bar says which runs; measure CPU load and delay on a
  slower PC; compare with Maxine on the same clips
- ❌ PC card 02: one "Voice" choice (Off / Noise removal / Noise + echo removal) and a Strength slider, greyed out with
  a reason when nothing supported is there; tests, screenshots, README table

**Smaller**
- ❌ Update notifications: run the Android `UpdateCheckTest` on this PC; a one-click in-app installer (PC zip swap,
  Android PackageInstaller)
- ❌ Re-upload `docs/media-kit/social/social-preview.jpg` as the repo's social preview if it should match the current
  render exactly (GitHub has no API for it)

**Dropped** (the user's call): real Pixel and Android 9-15 phones, a real low-end phone for the 720p fallback, the
native Zoom and Teams apps and the Windows 10 path, an own microphone driver, a click sound for photos, and the
idea of taking Halation, Chromatic aberration, Light leaks and Grain size out of the UI (all still there).

## Done

**Phone app** (Kotlin, Android 9+, no third-party libraries)
- ✅ Camera2 + H.264/HEVC streaming up to 4K30 / 1080p60, mic audio, pairing code with lockout, mDNS; both landscape
  directions, rotation reported, Start/Stop, Dim screen; every lens including hidden physical ones (`"0:7"`), e.g.
  the S25 Ultra's 3x and 5x teles (§2)
- ✅ The Pixe11 design (Midnight and Light, cobalt, Lucide headers, status dot); usage timer and history (card 02)
- ✅ Focus card synced with the PC (`focus_diopters`), remembered per lens; checked on the Redmi and on every S25 lens,
  hidden teles included (§8 A)
- ✅ Microphone off by default on a new install; the permission asked only when it's switched on (§8 B)

**PC app** (Python 3.14, PySide6)
- ✅ Decode (d3d11va), preview, mirror/flip/rotate, auto-rotate, all camera controls; sources: phone, webcam, picture,
  GIF, video
- ✅ Own virtual cameras named Pixe11 (DirectShow; Media Foundation on Windows 11), listed in installed apps; phone mic
  to VB-Cable, renamed "Pixe11 Microphone"
- ✅ Colour: 3D LUTs, 11 film looks, effect sliders baked into one table; the Simple view (7 sliders with hints) and
  Advanced; presets (export/import, can carry overlays); changes ease in (§3, §4, §6)
- ✅ Effects: ASCII, heat, fisheye lens, AI depth (Depth Anything V2 Small: depth view, fog, background blur), aspect
  bars, Zoom & Pan (§7)
- ✅ Overlays (card 07): pictures, GIFs, videos; drag on the preview, size, rotation, opacity, chroma key, speed / play
  once, under or over the effects; drawn in the GPU chain's one job, the CPU's bytes exactly (§8 C)
- ✅ Photo and record (F9 / F10): PNG, and MP4 with NVENC/AMF/QSV or x264 and the phone mic (§7 B)
- ✅ Focus peaking on the preview while the Focus slider moves (§8 A)
- ✅ GPU chain (OpenGL 3.3): transform + colour + effects + overlays as one upload and one readback, CPU fallback
  within ~3 code values
- ✅ The Pixe11 design (Midnight / Light, any accent, Geist), numbered collapsible cards, signal path, usage timer,
  settings panel, one app at a time with a tray option, update notifications

**Measured** (details in the history)
- ✅ 1080p60 from the S25 Ultra over Wi-Fi: no look 59.3 fps, Portra 400 ~58.5; Dreamy 59.2 fps (min 57.1) after the
  decode-queue fix (30 packets, skip output instead of flushing)
- ✅ Whole 1080p chain at 60 frames/s (RTX 3080 Ti, `tools/bench_overlays.py`): Portra 400 + Mirror 8.5 ms; with 3
  overlay layers incl. a full-frame video 11.1 ms (2% of frames over 16.7 ms); the CPU alone takes 19 ms
- ✅ Depth on an RTX 3080 Ti: model 5.5 ms (DirectML), pass 1.2-1.7 ms; CPU model 65 ms, blur pass 52 ms

**Release and repo**
- ✅ v0.4.0 on GitHub Releases (`Pixe11-windows.zip`, `Pixe11-android.apk`), one `VERSION` for both apps
  (`docs/releasing.md`); MIT licence (the packaged PC folder is GPL through FFmpeg's x264/x265), third-party
  notices, `SECURITY.md` (the stream is unencrypted on the LAN)
- ✅ Public repo: README with screenshots and media kit, `CONTRIBUTING.md`, templates, renamed to Pixe11; CI for the PC
  and Android tests on every PR (path-filtered); rulesets protect `master` and `v*` tags
