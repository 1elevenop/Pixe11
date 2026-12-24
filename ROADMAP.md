# Pixe11 roadmap

The live plan: ✅ done · ❌ not done · ➖ dropped. Update the marks, and add new items and measured numbers, in the
same change as the work. Every step and measurement up to 2026-12-16 is in `docs/roadmap-history.md` (§ numbers
below point there). Current release: **v0.5.1** (2026-12-23).

## Open

**Decided**
- ✅ 2026-12-23: `docs/superpowers/` and `CLAUDE.md` stay in the public repo

**USB cable mode** (requested 2026-12-16; built for 0.5.0 on 2026-12-17 through adb, `pc/phonecam/usb.py`)
- ✅ Card 01 lists a phone on the cable as "<phone> (USB)" next to the Wi-Fi ones: pick it, type the code,
  Connect. No Wi-Fi, no typed address, no terminal. The address field holds `usb:<serial>`; the PC polls
  `adb devices` and forwards a local port to the phone's 4747 (kept per phone, so a reconnect after a replug
  finds it again). The phone side is unchanged apart from a hint and "No Wi-Fi · USB cable only"
- ✅ Route 2, adb: found in the Android SDK or on PATH; otherwise **USB cable…** downloads Google's
  platform-tools on request into `%LOCALAPPDATA%\Pixe11\platform-tools` (not bundled: platform-tools come
  under Google's SDK licence). Card 01 says when the phone still has to allow USB debugging
- ✅ Checked on the Redmi: 1080p30 over the cable 29.6 fps (min 29), and the phone charges while streaming; the
  PC app connected by `usb:<serial>` and streamed
- ✅ Route 1, USB tethering (no developer mode), built 2026-12-22, `pc/phonecam/tether.py`: card 01 lists the phone as
  "Phone (USB tethering)" from Windows' adapter list, warns when Windows sends the PC's internet through the phone,
  and **Keep internet on Wi-Fi** raises that adapter's metric (one UAC prompt). The phone shows its USB address
- ✅ Route 1 on the user's PC, 2026-12-22 (Ethernet, not Wi-Fi). Redmi, USB debugging off: listed, 1080p30 streams, the
  metric change holds through a replug, and the video is back by itself 10 s after tethering is on again (same address).
  Samsung phone: listed, streams, the warning shows and clears
- ✅ Two faults found there and fixed: the PC's IPv6 internet stayed on the Samsung with no warning (Ethernet had no IPv6,
  so the metric could not help); and a new phone was not listed while Pixe11 was reconnecting to another one
- ✅ Phone card 01: **Turn on USB tethering** opens Android's page while a PC is on the cable (Android turns tethering off
  at every unplug, and an app may not turn it on)
- ✅ Checked on the S25 Ultra, 2026-12-22: that button opens the right page; the phone shows its USB address with Wi-Fi off;
  after **Keep internet on Wi-Fi** Windows uses the phone for neither IPv4 nor IPv6 (the IPv6 route stays listed, but
  ignored); after a replug those settings hold and the 1080p30 video is back by itself 5 s after tethering is on again
- ✅ Checked on the Redmi, 2026-12-22: that button opens the right page, the phone shows its USB address with Wi-Fi off, and
  the PC lists it while Pixe11 is reconnecting to the S25 Ultra
- ✅ Measured against Wi-Fi on the Redmi, 2026-12-22 (USB tethering, 1080p30, two 15 s runs each): 29.7 fps on both;
  command round trip 0.9 ms on USB, 2.4 ms on Wi-Fi (not camera-to-screen delay); mean jitter 7.3-9.6 ms against
  9.0-10.9 ms. Its camera offers neither 1080p60 nor 4K30
- ❌ Measure the S25 Ultra against Wi-Fi: delay, jitter, 1080p60 and 4K30 over the cable

**Voice effects for the phone mic** (§5; on the PC, between the phone audio (48 kHz mono) and VB-Cable)
- ✅ 2026-12-22: noise removal on every PC with DeepFilterNet3 (`phonecam/voice.py`, 8.6 MB, bundled, MIT; design in
  `docs/superpowers/specs/2026-12-22-voice-noise-removal-design.md`). Card 02: Voice (Off / Noise removal) and Strength
  (80 % at first). 30 ms delay; 1.05 ms of work per 10 ms of sound (one core, Linux test machine). A test clip with
  white noise 10 dB below the voice: 44 dB less noise at 100 %, 14 dB at 80 %, voice level within 0.3 dB. When it
  fails or falls behind, the normal sound goes on and card 02 says why
- ❌ Check on the user's PC with real fan, keyboard and echo clips: does it sound natural, is 80 % the right default, and
  does the phone's own noise filter plus this one make the voice thin
- ❌ Measure the load on a slower PC, with the video effects running
- ❌ NVIDIA Maxine for "Noise + echo removal": only if it is clearly better on the same clips and its licence lets us ship it

**iPhone app** (requested 2026-12-22, paused the same day; not in this tree)
- ❌ Steps 1 and 2 are written and passed the iPhone simulator test, never a real iPhone. The code, design and plans are
  in commit `cbad6a5`; to bring them back, revert the commit "Set the iPhone app aside"

**Smaller**
- ❌ Re-upload `docs/media-kit/social/social-preview.jpg` as the repo's social preview if it should match the current
  render exactly (GitHub has no API for it)

**Dropped** (the user's call): real Pixel and Android 9-15 phones, a real low-end phone for the 720p fallback, the
native Zoom and Teams apps and the Windows 10 path, an own microphone driver, a click sound for photos, and the
idea of taking Halation, Chromatic aberration, Light leaks and Grain size out of the UI (all still there).

## 0.5.1 (released 2026-12-23)

- ✅ Updater: swaps only Pixe11's own files, so the user's files in the folder stay; puts everything back when a file
  is locked; waits until Pixe11 has closed; a message stays on screen when an old copy is kept. The Windows zip is now
  `Pixe11-windows-x64.zip`; a 0.5.0 PC installs it by hand once
- ✅ Presets: an imported preset asks before it uses pictures or videos; overlays open only files on this PC
- ✅ Camera: the call app keeps its picture when the size changes, after Disconnect / Connect and after a restart of
  Pixe11 (black bars until the app closes the camera). On the real driver with a test reader: picture back after 0.02 s
  (size change), 0.12 s (close and reopen), 0.07 s (restart at another size)
- ✅ Recording: a recording cut off by a crash plays up to about 4 s before the end; sound stays in time after Wi-Fi
  breaks and a late mic; a write error shows at once and says what is in the file
- ✅ Pairing (phone): wrong codes count for each device, with a shared limit for all; new code after 100 wrong codes
- ✅ A message that cannot be read leads to a reconnect
- ✅ Card titles are no longer squeezed when the open cards almost fit the window height: the panel scrolls
- ✅ The right-hand panel is measured with every card open: cards closed at the start were cut off when opened later
- ✅ Android unit tests: 235 (the test that failed at random is fixed)
- ✅ Update checked in the packaged app with a local server, 2026-12-23: normal update, the user's own files, locked files,
  bad downloads and broken zips; every failure gave the old version back. After a failed update the button is now
  Download (before, the message named a button that was not there)
- ✅ Tests, 2026-12-23: PC suite 866 passed, the 3 real camera tests too; on the Redmi 0.5.1 installs over 0.5.0, keeps
  the pairing code and settings, streams 1080p30 and reconnects
- ✅ Lag on the Redmi: one 60 s run at 1080p30 fell 0.5-0.8 s behind, right after the install and with the PC busy. Repeated
  the same day, 70 s each: 1080p30 and 720p30 both 29.6 fps, added delay under 25 ms from start to end. Its software
  H.264 encoder takes 3.3 of 8 cores at 1080p30, 1.8 at 720p30. The cause of the first run was not found
- ❌ A real call in Zoom or Teams, a recording with a phone mic, and pairing on the S25 Ultra
- ✅ v0.5.1 published on 2026-12-23

## 0.6: secure pairing (released as v0.6.0)

Design and plan: `docs/superpowers/specs/2026-12-23-secure-pairing-design.md`, `docs/superpowers/plans/2026-12-23-secure-pairing.md`.

- ✅ TLS on port 4747, pairing by QR code or 6 digits, Paired PCs on the phone, old versions only with a switch (off)
- ✅ Redmi over adb, 2026-12-24: paired by numbers, reconnected without a code, locking the phone ends the pairing on the
  PC within 1 s, removing a PC ends its stream, the scanner's camera runs. 1080p30 in a dark room at 15 % battery: 19.6 fps
  with TLS, 19.5 without, in turns; the released 0.5.1 app gave 18.2 right after, so 0.6 is not slower
- ✅ 0.6 with the released 0.5.1 on the Redmi, each side: refused with the switch off, streams with it on
- ✅ Network check over Wi-Fi: 7.8 MB of pairing and stream, no JSON, token, name or H.264 start code readable
- ✅ The packaged PC app starts, speaks TLS 1.3 and shows the code
- ✅ The signed 0.6.0 APK installs over 0.5.1 on the Redmi. With the packaged PC app, 2026-12-24: a real QR code
  scanned from the monitor, streams 1080p over USB, and comes back about 5 s after the cable drops (twice)
- ✅ The signed 0.6.0 APK on the S25 Ultra over Wi-Fi, 2026-12-24: installed over 0.5.1, paired, 720p30 for over 6 minutes
  without a drop; 70 s of it measured in the PC app: mean 29.9 fps, one second at 22.5, the rest 28.7 or more
- ❌ Scan the QR code in both themes and in a dim room
- ❌ Redmi 1080p30 for 70 s in good light (at least 29 fps), S25 Ultra 1080p60, Wi-Fi break, USB tethering, reinstall
- ✅ Review by a fresh reviewer, 2026-12-24: no break in the pairing itself. Fixed: the old protocol at a new address of a
  paired phone, a waiting PC that blocked others, "Paired" on the phone although the PC never got the token
- ❌ A list on the PC to forget a phone (an old version of the same model as a paired phone is refused until then)
- ✅ v0.6.0 published, 2026-12-24

## Logo "One Pixel" (goes out with 0.6)

- ✅ New logo "One Pixel" in cobalt (`art/logo`, the user's choice): PC, phone, README and media kit. The bunny stays as
  the mascot. The slot and the eyes stay open at 16 px
- ✅ New phone screenshots with the new logo (Redmi Note 8 Pro), and the media kit rebuilt with them

## Mascot "One Pixel"

- ✅ The One Pixel character in cobalt replaces the black bunny (2026-12-25, the user's choice): the PC app's empty
  preview, the phone app's "Press Start", the PC screenshots and the media kit. Same picture in Midnight and Light
- ✅ New phone screenshots with the new mascot (Redmi Note 8 Pro, the signed release build), and the media kit rebuilt
- ✅ v0.6.1 published, 2026-12-25. The website is live at https://pixe11.amplify.app

## Done

**Phone app** (Kotlin, Android 9+, no third-party libraries)
- ✅ Camera2 + H.264/HEVC streaming up to 4K30 / 1080p60, mic audio, pairing code with lockout, mDNS; both landscape
  directions, rotation reported, Start/Stop, Dim screen; every lens including hidden physical ones (`"0:7"`), e.g.
  the S25 Ultra's 3x and 5x teles (§2)
- ✅ The Pixe11 design (Midnight and Light, cobalt, Lucide headers, status dot); usage timer and history (card 02)
- ✅ Focus card synced with the PC (`focus_diopters`), remembered per lens; checked on the Redmi and on every S25 lens,
  hidden teles included (§8 A)
- ✅ Microphone off by default on a new install; the permission asked only when it's switched on (§8 B)
- ✅ One-click update (0.5.0, `ApkInstaller.kt`): download, size + SHA-256 check, same package + signing key + newer
  version, then PackageInstaller (Android confirms). The Redmi runs the released 0.5.0. Checked on it: a 0.4.9
  test build installed 0.5.0
  from a local test server and kept its settings. `UpdateCheckTest` runs on this PC (9 tests)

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
- ✅ One-click updates (0.5.0, `installer.py`): download, size + SHA-256 check against GitHub's asset digest, unpack
  next to the app folder, a PowerShell helper swaps the folders after Pixe11 quits and restarts it (old folder
  restored on failure). Checked: a packaged 0.4.9 copy updated itself to 0.5.0 from a local test server

**Measured** (details in the history)
- ✅ 1080p60 from the S25 Ultra over Wi-Fi: no look 59.3 fps, Portra 400 ~58.5; Dreamy 59.2 fps (min 57.1) after the
  decode-queue fix (30 packets, skip output instead of flushing)
- ✅ Whole 1080p chain at 60 frames/s (RTX 3080 Ti, `tools/bench_overlays.py`): Portra 400 + Mirror 8.5 ms; with 3
  overlay layers incl. a full-frame video 11.1 ms (2% of frames over 16.7 ms); the CPU alone takes 19 ms
- ✅ Depth on an RTX 3080 Ti: model 5.5 ms (DirectML), pass 1.2-1.7 ms; CPU model 65 ms, blur pass 52 ms

**Release and repo**
- ✅ v0.5.0 on GitHub Releases (2026-12-18: USB cable mode, one-click updates; before it v0.4.0 on 2026-12-12):
  a Windows zip (named `Pixe11-windows-x64.zip` from 0.5.1) and `Pixe11-android.apk`, one `VERSION` for both apps
  (`docs/releasing.md`); MIT licence (the packaged PC folder is GPL through FFmpeg's x264/x265), third-party
  notices, `SECURITY.md` (the stream is unencrypted on the LAN)
- ✅ Public repo: README with screenshots (USB cable and the update bar too) and media kit, `CONTRIBUTING.md`, templates, renamed to Pixe11; CI for the PC
  and Android tests on every PR (path-filtered); rulesets protect `master` and `v*` tags
