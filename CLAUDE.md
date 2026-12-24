# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Pixe11 turns an Android phone (or a PC webcam, or a picture/GIF/video file) into a Windows virtual camera named
**Pixe11**. The phone streams H.264/HEVC + mic over Wi-Fi; the PC app decodes, applies transform /
colour / effects, and feeds the Pixe11 DirectShow camera (video) and VB-Cable (audio).

- `android/`: Kotlin phone app (Camera2, MediaCodec, foreground service). Package `dev.phonecam`, minSdk 28, no third-party libraries.
- `pc/`: Python 3.14 + PySide6 Windows app, managed with uv. Package `phonecam`.
- `pc/native/pixe11-cam/`: the virtual camera driver (fork of softcam, C++).
- `protocol.md`: the wire protocol (TCP 4747, mDNS `_phonecam._tcp`). `protocol/vectors.json`: shared test vectors checked by both `pc/tests/test_protocol.py` and `android/.../net/ProtocolTest.kt`.
- The project was called PhoneCam, then EyeX1 (renamed to Pixe11 on 2026-12-05). Code identifiers, the QSettings store (`PhoneCam/PhoneCam`) and the protocol keep PhoneCam on purpose. Everything EyeX1 was renamed to Pixe11 on 2026-12-12 (install folder `C:\Program Files\Pixe11`, `pixe11cam.dll` / `pixe11mfcam.dll`, shared-memory names, `pc/native/pixe11-*`, `PIXE11_*` variables); the camera CLSIDs did not change, so apps keep the camera they picked. EyeX1 is left only where old installs and files are read: `install_vcam.ps1` / `install_mfcam.ps1` remove an EyeX1 install first, `vcam.py` uses one until then, presets with `eyex1_preset` load, the old camera name is skipped as a source. `phonecam.appdata` moves `%LOCALAPPDATA%\EyeX1` to `Pixe11` once.

`ROADMAP.md` is the living plan: ✅ done / ❌ not done. Update its marks (and add new items and measured numbers) in the same change as the work.

## Commands

PC (run from `pc/`):

```
uv sync
uv run python -m phonecam                     # run from source (--connect HOST[:PORT] --code 1234, --settings F.ini, --log F)
uv run python -m pytest -q                              # full suite (~870 tests); for speed, run the two parts below at the same time
uv run python -m pytest -q tests --ignore=tests/test_ui.py  # the rest, about 6 min; CI runs it and test_ui.py as two parallel jobs
uv run python -m pytest -q tests/test_ui.py                 # about 1.5 min
uv run python -m pytest -q tests/test_looks.py -k 30_fps    # measures speed: run it alone
uv run python -m pytest -q tests/test_effects.py -k name   # one file / one test: prefer targeted files while iterating
uv run python tools/make_mascot_assets.py     # rebuild every logo/icon (PC + Android res) from art/logo and art/mascot
uv run python -m tools.screenshots            # README shots of the PC app (idle Midnight/Light, live look)
uv run python -m tools.make_media_kit         # docs/media-kit: logos, icons, colour/type sheets, social preview
uv run python -m tools.bench_pipeline         # per-stage ms of the 1080p output chain
uv run python tools/fake_phone.py --port 4747  # a fake phone speaking the protocol
uv run python tools/probe_phone.py HOST CODE   # connect to a real phone, print HELLO/CONFIG, decode N s
uv run python -m PyInstaller --noconfirm phonecam.spec  # packaged build -> pc/dist/Pixe11/Pixe11.exe
```

Android (run from `android/`): `gradlew.bat testDebugUnitTest --offline`, `gradlew.bat assembleDebug --offline`,
then `adb install -r app\build\outputs\apk\debug\app-debug.apk`. Reinstalling restarts the phone app and
drops a live stream. One unit test: `gradlew.bat testDebugUnitTest --tests "dev.phonecam.camera.LensTest"`.
`StreamServerTest.concurrentWrongCodesAreReportedInOrder` sometimes fails by chance: run it again before you look for a cause.
- Release: `gradlew.bat assembleRelease --offline -x lintVitalAnalyzeRelease -x lintVitalReportRelease -x lintVitalRelease`
  (offline, the lint task can't download its jar). Signing comes from the gitignored `android/keystore.properties`
  (`docs/android-release.md`). The user's phones run the release build: install the release APK over it to keep
  the pairing code and settings; a debug APK has a different signature and needs an uninstall first (resets them).

Cameras (PowerShell, from the repo root): `pc\tools\build_vcam.ps1`, then `pc\tools\install_vcam.ps1` (one UAC prompt; `-Uninstall` removes both). On Windows 11 they also build and install the Media Foundation camera (`build_mfcam.ps1`, `install_mfcam.ps1`); `-WindowsCameraOnly` installs it alone (Windows serves a virtual camera to one app at a time, so the DirectShow camera stays by default). Installing stops Frame Server, which interrupts any camera in use. Installing also lists "Pixe11" in Windows' installed apps (HKLM `...\Uninstall\Pixe11`, scripts copied to `C:\Program Files\Pixe11\uninstall`); its Uninstall removes the cameras and the listing, not the portable app folder.

Version: the root `VERSION` file is the one source (`phonecam/version.py`; the Android build makes versionName and versionCode = major·10000+minor·100+patch from it). Both apps check GitHub `releases/latest` (at most every 6 h, quiet offline) and show "Update available" when the tag is newer (`phonecam/updates.py` + `update_bar.py`, `UpdateCheck.kt`); `docs/releasing.md` is the publish guide. Tests switch the check off in `tests/conftest.py`.

GitHub Release files: `pc\tools\make_release.ps1` (version from `VERSION`) builds `pc\release\Pixe11-windows-x64.zip` (app + camera DLLs + install scripts + `Install cameras.cmd`) and the signed `Pixe11-android.apk`; then `gh release create vX.Y.Z` with both. Keep those file names: the README links `releases/latest/download/<name>`.

One-click update (0.5.0): `phonecam/installer.py` (PC: download, check size + SHA-256 against the GitHub asset
`digest`, unpack next to the app folder, a PowerShell helper swaps only Pixe11's own files after Pixe11 quits, so
the user's files stay; `_internal\release-files.txt` lists Pixe11's files; `<folder>.old-<version>` is kept when it
has other files; only in the packaged app) and `ApkInstaller.kt` (phone: PackageInstaller). Test them against a local server with
`PIXE11_UPDATE_URL` (PC) or `-Ppixe11UpdateUrl` (Android build); `docs/releasing.md` has the steps.

USB cable mode: `phonecam/usb.py` polls `adb devices` and forwards a local port to the phone's 4747; card 01
lists those phones as "(USB)" and the address field holds `usb:<serial>`. adb comes from the SDK/PATH or is
downloaded on request into `%LOCALAPPDATA%\Pixe11\platform-tools`. Tests switch the polling off (`conftest.py`).
USB tethering (no adb): `phonecam/tether.py` polls Windows' adapters; the gateway of an RNDIS/NCM adapter is the
phone, listed as "Phone (USB tethering)" with a plain `ip:4747` address. It also sees when Windows sends the internet
through the phone (IPv4 or IPv6), and card 01 then offers a metric change that also ignores the phone's IPv6 route (UAC).
On the phone, `TetherAddressWatcher` shows the address and `UsbCableWatcher` offers a button to Android's tethering page.

Phone mic name: `pc\tools\rename_mic.ps1` renames VB-Cable's "CABLE Output" to "Pixe11 Microphone (VB-Audio Virtual Cable)" for every app (`-Restore` undoes it, `-List` is a dry run). Never rename "CABLE Input": the app plays into it by that name.

Notes:
- The packaged exe logs to `%LOCALAPPDATA%\Pixe11\pixe11.log`.
- The Desktop/Start-menu shortcuts (`pc\tools\make_shortcut.ps1`) point at `pc\dist\Pixe11\Pixe11.exe` of the checkout they were made from.
- PyInstaller cannot replace the build while `Pixe11.exe` is running.
- The UI tests use Qt's `offscreen` platform, which has no OpenGL. So `tests/test_gpu.py` runs the GPU check in a subprocess with `QT_QPA_PLATFORM=windows`, and skips on machines without OpenGL 3.3.
- `PIXE11_NO_GPU=1` forces the CPU path.

## PC architecture

The output chain per frame (`pipeline.Pipeline._transformed`, same for phone and local sources):

```
decode (d3d11va) -> nv12_transform (mirror/flip/rotate, + phone auto-rotate)
  -> Zoom & Pan crop/rescale (effects.zoom_crop / pipeline.nv12_zoom)
  -> lens correction           (lens.py)
  -> ONE colour table          (colour.ColourBaker: LUT -> look colour -> effects colour sliders -> Heat, heat.py)
  -> optical effects           (looks.LookProcessor: glow/halation/leaks -> clarity -> sharpen -> vignette -> grain;
                                GPU via gpu.GpuEffects, CPU fallback)
  -> Depth, then ASCII         (depth.py: AI depth map as colours or fog; ascii_fx.py)
  -> overlays                  (overlay.OverlayStack: card 07 layers, never mirrored; GIF/video on their own threads;
                                a layer marked "under the effects" is blended before the colour table instead)
  -> aspect bars               (pipeline.letterbox_bars / paint_bars, after every effect)
  -> vcam.send (NV12 -> BGR24) + preview (<=960 px wide, <=30 fps; focus peaking, peaking.py, is drawn here only)
  -> capture (Pipeline._capture): a waiting photo, the recording (capture.Recorder)
```

Changes ease in: Zoom & Pan move toward the slider per frame (`Pipeline._step_zoom`), and a new colour
table (or a GPU look) cross-fades in by running the old and new chain and blending (`Pipeline._faded`,
`FADE_S`). Tests switch both off in `tests/conftest.py`; turn them back on with monkeypatch to test them.

Frames stay **NV12 end to end**; nothing converts to RGB per frame on the CPU.

While an app watches the camera, `vcam.py` keeps the camera's size and fits other sizes into it with black
bars. The size is remembered over a restart (`camera-size.txt` in `%LOCALAPPDATA%\Pixe11`).

With a GPU, `gpu.GpuEffects.process` runs transform + colour table + effects as one upload and one readback
(`Pipeline._gpu_chain`). With Zoom or the 720p cap, the transform and swscale resize stay on the CPU and the
GPU does colour + effects. The transform and colour pass is byte-exact with the CPU; the effects are within ~3
code values. Both paths must stay that way (`test_gpu.py`).

**Colour is baked, not computed per frame.** `lut.Nv12Lut` bakes any `apply_rgb(rgb)` function into a
table indexed by (U, V quantised to 6 bits, Y at 8 bits); `NV12Tables.apply` is two gathers, threaded in
stripes.
- A fast bake evaluates the function only at `lut.knot_rgb()` (81 luma knots, denser in the shadows) and interpolates. It's within 2 code values of the exact bake, which a test guards.
- `colour.ColourBaker` composes LUT, then look grade, then `effects.grade`, into one table. It caches the raw LUT and look results, so a slider change re-runs only what it affects.
- Bakes run on worker threads in `ui.py` with latest-wins (`_update_colour`). A state equal to the current one is skipped.

**Effects sliders** (`effects.py`): `SLIDERS` drives everything (UI rows in `controls.py`, QSettings keys
`effects/<key>`, `Adjustments` fields).
- **Colour sliders** (tone, colour, colour mix, colour grading) go into the colour table.
- **Spatial sliders** (`spatial=True`: grain, glow, vignette, zoom, ...) never touch the colour table. `effects.film_effects` merges them with the selected look's own `looks.Effects` (look effects scaled by look strength, sliders added on top).
- `Adjustments.colour_part()` is what the colour state sees.
- Every slider defaults to 0 = off. Units follow the user's recipe table in `docs/roadmap-history.md` §3 (exposure in stops; Vignette negative = darker).
- Sliders whose values come per band or region (colour mix, colour grading) use `controls.BandPicker`.

**Looks** (`looks.py`): each of the 11 looks is a colour function (baked into the colour table) plus `Effects`.
- `LookProcessor.frame_params` prepares one frame's small inputs: the 1/8-size glow and leak maps, the grain textures and the random offsets.
- The CPU path (`_effects`, integer maths, striped) and the GPU path (`gpu.py`, two GLSL 3.3 fragment shaders through PySide6's QtOpenGL) both consume `frame_params`, and must stay within ~3 code values of each other; `test_gpu.py` checks it.
- Grain and vignette textures live in shared module caches. `ui._update_film` builds and `warm()`s a new processor off the video thread, so the first frame after a change doesn't stall.

**Voice** (`voice.py`, no Qt): noise removal for the phone mic, DeepFilterNet3 on the CPU.
- `Pipeline.on_audio` -> `VoiceWorker.push` -> `Pipeline._sound` (VB-Cable and the recorder). Off = the same bytes on the network thread; on = cleaned on the `phonecam-voice` thread.
- `Cleaner` gives back exactly as many samples as it took, `DELAY` (30 ms) later. The worker keeps the normal sound of what is still inside, so a failure, a slow PC or switching off never leaves a gap. The recorder places sound by its sample count, so keep that rule.
- `tools/make_voice_model.py` makes the files in `assets/voice` from the official export and checks that both give the same output.

**GPU rules**:
- `gpu.prepare()` runs once on the GUI thread (offscreen surface plus a probe context).
- Each worker thread creates its own `GpuEffects` (GL contexts are per thread) and releases it when the thread ends (`Pipeline._gpu_release`).
- Any GL error makes the pipeline switch to the CPU for the session.

**Threading** (`pipeline.py` docstring has the detail):
- Phone: a reader thread feeds a bounded queue, and a decode thread does the rest.
- Local sources: one source thread.
- `on_*` callbacks are called from worker threads. `ui.py` marshals them to Qt through a `QObject` bridge of signals, and drops ones that arrive after Disconnect.

**UI**:
- The Pixe11 design language (2026-12): Midnight and Light themes, cobalt accent, Swiss/editorial type, Lucide line icons, a dot-grid backdrop, and cobalt light only for what is live. Every colour, spacing, radius and motion value is a token in `theme.py`; don't hard-code colours elsewhere. Geist and Geist Mono are bundled in `phonecam/fonts` (no third family).
- Theme is live module state: `theme.set_theme(mode, accent)` fills `COLORS` from the `PALETTES` (`"dark"` is shown as Midnight) plus derived accent tokens (`accent_text`, `accent_hover`, `accent_soft`); `theme.restyle` re-applies the app stylesheet and recolours every `theme.glow` effect. `danger` stays red whatever the accent; `on_accent` is black or white by luminance. Tests reset it to dark + cobalt in an autouse fixture (`tests/conftest.py`). Switch and chevron images for the stylesheet are drawn per theme into a temp folder (`theme._stylesheet_images`).
- Text roles live in the stylesheet (`display`, `title`, `eyebrow`, `section`, `value`, `state`, `dot` + `tone`, card tabs); `set_props` also makes `section`/`eyebrow`/`tab` uppercase and tracked through the font (QSS can't). What a stylesheet can't colour is redrawn by `MainWindow._paint_accent_art`: the section icons (`theme.tinted_icon`, Lucide SVGs in `phonecam/assets/lucide` mapped by `theme.LUCIDE`; the older Affinity PNGs in `assets/icons` are only a fallback), the gear and the timer.
- Photo and Record (`capture_bar.CaptureBar`, under the preview; F9 / F10) save the output frame, after every effect. `capture.py` has no Qt: PNG photos, and MP4 recordings on one encoder thread (NVENC/AMF/QSV, else x264; the phone mic as AAC). The pipeline only copies frames into its queue, which drops from the file, never from the camera. Folders: Settings -> Photos & videos (`capture/photos_dir`, `capture/videos_dir`), default Pictures\Pixe11 and Videos\Pixe11. The MP4 is written in fragments (`hybrid_fragmented`), so a cut-off recording still plays; a normal Stop
makes it an ordinary MP4. `SoundTrack` keeps the sound in time with the video, and `Recorder.failed` reports a write error at once.
- The signal path (`signal_path.SignalPath`, above the preview) is fed by `MainWindow._refresh_path` from real state only; don't put invented numbers in it.
- Cards (`widgets.Card`) are numbered and collapsible, and their open state is remembered; a card's key picks its icon (`widgets.CARD_ICONS`).
- The right-hand panel has a fixed width measured by `MainWindow._fit_controls` (again on first show). A combo that grows to its contents on show clips every row, so panel combos use `AdjustToMinimumContentsLengthWithIcon`.
- Bottom-right: the usage timer and the gear that opens `settings_panel.SettingsPanel` (accent, Midnight/Light, usage history). "In use" = Pixe11 is delivering video to the virtual camera / phone audio to VB-Cable (`camera_active` / `mic_active` in the stats); it does not ask whether an app is watching: softcam's connected flag goes off about 0.5 s after the app closes, but it is also on for an app that only waits for another size, and it does not cover the Windows camera or the mic. Logic in `usage.py` (phone: `UsageLog.kt`, card 02).
- Logo: "One Pixel", `art/logo/master-white.svg` / `master-black.svg` (approved: scale it, never redraw it). `tools/make_mascot_assets.py` builds every icon from it: white on a cobalt `#2057D4` tile, the mark larger at 48 px and below so the slot and the eyes stay open at 16 px. The logo never follows the theme or the accent. The window icon is `pixe11.ico` (one drawing per size), not the PNG. The mascot is the One Pixel character in cobalt (`art/mascot/one-pixel`: `figure.png` builds `mascot-figure.png`, shown while there is no video, the same in both themes). The black bunny in `art/mascot` was the mascot before; `bunny-logo.png` and `head-goggles-logo.*` are earlier logos, kept but not built.

**Connection and pairing** (0.6; `protocol.md` has the wire part):
- `secure.wrap` does TLS and gives `F`, the SHA-256 of the phone's certificate. `net.PhoneClient` looks the token up by
  `F` before it sends anything. One thread owns the TLS socket (an SSLSocket breaks with two).
- `pair_client.py` (no Qt) is the conversation, `pair_flow.PairFlow` runs it for the window with `pair_panel.PairPanel`,
  `paired.PairedPhones` stores tokens with DPAPI, on the GUI thread only (QSettings).
- The old protocol needs `allow_old` (Settings, `security/allow_old`, off) and never applies to a saved phone, by name
  or address (`PairFlow.known`). Keep both rules: a paired phone must not be moved to the unencrypted protocol.

## Android architecture

- `StreamService` (foreground service) owns the server, the camera and the encoder. `MainActivity` binds to it and shows its state; the stream goes on without it.
- Threads: streaming state lives on the `phonecam-control` HandlerThread, all Camera2 work on `phonecam-camera`. Server callbacks and the Activity only post to the control thread.
- Surfaces: `CameraController.open` / `close` and `StreamService.detachPreview` block until the camera stops drawing into a surface that is no longer wanted. Stop the camera before `VideoEncoder.stop`.
- `net/StreamServer` serves one client: a reader thread, and a writer thread that drains `SendQueue`. The PC drops a connection after 3 s of silence, so STATUS goes out every second.
- Pairing (0.6): `net/PhoneIdentity.kt` (key and certificate), `net/PairingSession.kt` (the 2-minute window and the
  conversation), `net/PairedPcs.kt` (saved PCs, token hashes only), `PairActivity` + `PairScreen.kt` (screen; leaving it
  closes the window), `QrScanner` (closes its camera before `scanned()`: a paired PC opens the stream's camera).
- `net/AuthGate.kt` is for the old protocol only. It decides when a pairing code may be checked: a lock for each address, a shared limit for all,
  and a new code after 100 wrong ones.
- The encoder runs only while a PC is paired; the camera runs while there is an encoder or a visible preview.
- CONTROL (`camera/ControlHandler`): camera settings go to the running session; `stream` / `switch_camera` restart the stream.

## Phone ↔ PC protocol

- Framing is `type:u8 | len:u32 BE | payload`.
- Every change must stay backward compatible: new JSON keys are optional on both sides, and `protocol.md` documents every one.
- HELLO lists `cameras`, each with optional `label`.
- A camera `id` is either a public Camera2 id (`"0"`) or a hidden physical lens of a logical multi-camera, `"<logical>:<physical>"` (`"0:7"`). The phone streams a hidden lens by opening the logical camera and calling `setPhysicalCameraId` on every output (`camera/Lens.kt`, `CameraController.createSession`).
- This exists because Samsung's logical camera never switches to some lenses on zoom (the S25 Ultra's 5× periscope).
- The PC treats ids as opaque strings.
