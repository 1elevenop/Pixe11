# Roadmap history (frozen 2026-12-16)

The full roadmap up to 2026-12-16, with every step, measurement and decision. The live list is `ROADMAP.md`;
this file is not updated any more. Section numbers (§1-§8) and item numbers below are the ones older commits and
plans refer to.


Living to-do list. Update the marks after every change: ✅ done · ❌ not done yet · ➖ dropped.

## Open tasks (2026-12-04)

Every ❌ below, grouped by what it needs. The details and measurements stay in the numbered sections.

**A. Can be done now, on this PC (no extra hardware)**
1. ✅ Merge PR #10 (reapplies #8, which #9 reverted): settings popup, usage timer, mascot logo, GPU chain, accent + neon UI
2. ✅ Full PC test suite in one run on the merged code (2026-12-04, with the logo, Media, easing and aspect
   changes: 483 passed, 2 skipped (GPU-only), 25 min)
3. ✅ Android 12, 14 and 15 emulator stream tests (2026-12-05, all streamed back and front camera with audio, §2)
4. ✅ Smoother effect and zoom changes: ease between old and new values instead of jumping (§4.6)
5. ✅ Sources: videos and GIFs as well as still images (§4.5)
6. ✅ Aspect ratio with letterboxing (§Effects C)

**B. Needs the user's phones (Redmi Note 8 Pro, Galaxy S25 Ultra)**
7. ✅ Re-measure decode on a real phone stream: d3d11va vs software (speed step 5; Redmi, 2026-12-04)
8. ✅ 1080p60 with a look, live from a phone (S25 Ultra over Wi-Fi, 2026-12-04, §1080p60): no look 59.3 fps, Portra 400
   ~58.5 fps, Dreamy ~55 fps with dips to ~32. The Redmi tops out at 1080p30 (H.264 only): ~12.4 ms per frame there
8b. ✅ Dreamy at 1080p60 doesn't hold 60 fps: decode takes 4–6 ms at 60 fps (2.8 at 30) and the chain 8 ms, ~16.6 ms
   per frame with the camera conversion and preview; find what slows decode at 60 fps (GPU shared with the effects?)
   - Bench (2026-12-11, synthetic 1080p60 H.264 16 Mbit/s, real `Decoder` d3d11va + GPU Dreamy chain + camera BGR, RTX
     3080 Ti): decode alone is *slower the less often it runs*: 3.0 ms unpaced, 4.7 at 60 fps, 7.1 at 30 fps, so the
     GPU clocks down between frames; the decoder itself is fine. Decode + Dreamy one after the other held 60.0 fps
     (decode 4.5 / 6.0 p95, chain 9.2 / 13.4 ms); decode and chain on two threads also 60.0 fps. Not reproduced here
   - Likely cause of the dips: the decode queue. It held 4 packets; the 5th flushed them all and froze the picture
     until the next keyframe. Wi-Fi delivers frames in bursts, so this fired often: the 2026-12-11 log has 788 flushes,
     783 of them in ~1 h of **720p30** over Wi-Fi, where the chain has lots of headroom
   - ✅ Fix (`pipeline.py`): the queue holds up to 30 packets; when 2 or more are waiting the decode thread decodes the
     packet but skips its output (camera and preview), so a burst costs a few skipped frames instead of a freeze. Only a
     30-packet backlog still flushes. Logged once a second as "decoder catching up: skipped the output of N frames".
     Test: `test_backlog_decodes_every_packet_but_outputs_only_the_newest`
   - ✅ Live check (2026-12-11, S25 Ultra over Wi-Fi, H.264 20 Mbit/s 1080p60, real `Pipeline`, Dreamy on the GPU,
     40 s each, back to back, full PC test suite running at the same time): old queue (4, flush) 58.7 fps mean,
     min 42.6, 4 of 40 seconds under 54 fps, 6 flushes; new queue (30, catch-up) 59.2 mean, min 57.1, 0 seconds
     under 54, 0 flushes, 16 frames skipped in 40 s. 720p30 8 Mbit/s: 30.0 fps and 0 flushes either way (the Wi-Fi
     was calm; last night's 720p30 flushes did not come back in 40 s)
9. ✅ Look at the phone's new usage timer (card 02), launcher and notification icons on a phone (Redmi, LineageOS 23.2 /
   Android 16, release build of master 02405ca, 2026-12-04: card 02 counted a live session ("Camera + mic 1:05"),
   Usage history listed the last 5 sessions; the bunny shows in the app drawer and as the notification's icon
   ("EyeX1 · <phone IP>:4747 · code <code>", Stop action). Android 16 shows a silent notification's small icon
   neither in the status bar nor in the shade, so the monochrome `ic_notification` itself was not visible there)

**C. Public release (2026-12-05)**
0. ✅ **Release 0.4.0 (PC + phone), 2026-12-12.** `Pixe11-windows.zip` and `Pixe11-android.apk` (versionCode 400) on
   GitHub Releases as v0.4.0, built from the merged PR #26 with `pc\tools\make_release.ps1`; notes in
   `docs/release-notes/0.4.0.md` (PC users run `Install cameras.cmd` again)
10. ✅ MIT `LICENSE`, `THIRD-PARTY-NOTICES.md` and GNU licence texts in `licenses/`, bundled into the packaged PC app
   with every dependency's dist-info. PyAV's FFmpeg links x264/x265 (GPL-2.0+), so the packaged PC folder ships under the GPL
11. ✅ Prebuilt downloads on GitHub Releases: `Pixe11.exe` folder, both camera DLLs with an installer that needs no
   Visual Studio, and the release APK. v0.2.0 (2026-12-06, master 646dc3b): `Pixe11-windows.zip` (93 MB: app,
   `vcam\` DLLs, `tools\` install scripts, `Install cameras.cmd`) and `Pixe11-android.apk` (same signer as the
   phones). `pc\tools\make_release.ps1` builds both; README links `releases/latest/download/<name>`, so keep the names
12. ✅ Say the stream is unencrypted on the LAN (only the pairing code and lockout protect it): `SECURITY.md` and README
13. ✅ One version number for PC and phone: the root `VERSION` file (0.3.0) is the only source; `phonecam/version.py`
   and the Android build read it (checked 2026-12-11: the S25 Ultra runs versionName 0.3.0)
14. ✅ CI running the PC and Android unit tests on every PR (2026-12-12): `.github/workflows/ci-pc.yml` (pc/**,
   protocol/**: the window tests and the rest as two parallel Windows jobs) and `ci-android.yml` (android/**,
   protocol/**: `testDebugUnitTest` on ubuntu, JDK 21); each runs only when its files change. Green on PR #26:
   window tests 56 s, the rest 3 min 43 s, Android 1 min 19 s. Fixed on the way: the window job never finished
   (90-min timeout) because tests kept ~70 closed MainWindows and every theme change re-polished them all;
   `test_ui.py` deletes each test's windows now (47 s locally, was 50+ min). Runs whose tests all passed crashed at
   exit (0xC0000409/0xC0000005 from Qt teardown): `tests/conftest.py` ends the process with pytest's exit code
   through `TerminateProcess`. GitHub rulesets on the repo: `master` (no deletion or force-push, changes only
   through a PR; CI not required, since path-filtered checks would leave docs-only PRs waiting) and
   `release tags` (`v*` can't be deleted or moved)
15. ❌ Decide whether `docs/superpowers/` and `CLAUDE.md` stay in the public repo; make the repo public. The repo is
   already public (checked 2026-12-11) with both in it, so only the keep/remove decision is left (removing them now
   doesn't take them out of the history)
16. ✅ Renamed EyeX1 -> **Pixe11** (2026-12-05) in everything a user sees: window, camera names (DirectShow and Windows
   camera), mic rename script, `Pixe11.exe`, shortcuts, phone app label, docs. `%LOCALAPPDATA%\EyeX1` moves to
   `Pixe11` on first start. Kept on purpose: `C:\Program Files\EyeX1`, the DLL names, the shared-memory names and
   CLSIDs, `pc/native/eyex1-*`, asset file names, `eyex1_preset` in preset files, `EYEX1_*` variables
17. ✅ Public repo files: README with screenshots (`pc/tools/screenshots.py`), `CONTRIBUTING.md`, `SECURITY.md`,
   issue and PR templates, wider `.gitignore`; history scanned for keys, passwords and personal paths (none found)
18. ✅ Rename the GitHub repo to `Pixe11` (Settings -> General), then reinstall the cameras and phone app (item 16).
   Checked 2026-12-11: the repo and the `origin` URL are `1elevenop/Pixe11`, the DirectShow camera is named "Pixe11"
   with its installed-apps entry, the phone runs 0.3.0
19. ✅ README rewritten for the public repo (2026-12-06): hero shot of the PC app with a live look, the phone app in
   Midnight and Light, feature table, quick start. Media kit in `docs/media-kit` (logo marks and lockups, app icons,
   colour and type sheets, screenshots, 1280×640 social preview, 120 KB, and a 2x copy as the README banner), built by `pc/tools/make_media_kit.py`
   from the logo and `theme.PALETTES`; `tools/screenshots.py` also renders `live.png` (the plush render `art/mascot/figure-plush.png`, lossless,
   as a Media source through Kodak Portra 400) at 2x, 3200×1800, with the preview uncapped. Phone shots taken over adb with a clean status bar and the pairing code masked
20. ✅ Upload `docs/media-kit/social/social-preview.jpg` as the repo's social preview (Settings -> Social preview;
   GitHub has no API for it). Checked 2026-12-11: a custom 1280×640 preview is set; it is an earlier render of the same
   design (`figure-plush.webp` in the screenshot), so re-upload the current file if it should match exactly

**D. Next round (requested 2026-12-11)**
21. ❌ Voice effects on PC with an NVIDIA GPU: NVIDIA Maxine Audio Effects SDK on the phone mic, between the
   phone's audio and VB-Cable (§5)
22. ❌ The same voice effects on PCs without an NVIDIA GPU (AMD, Intel, no GPU), with a CPU fallback (§5)
23. ✅ Simpler Effects card for people who don't know photo editing: fewer sliders in front, the rest behind
   "Advanced" (§6, 2026-12-11; screenshots and README table 2026-12-16)
24. ✅ ASCII live effect with its own settings (§7 A, 2026-12-12)
25. ✅ Photo and record buttons at the bottom centre of the preview, save folders in Settings (§7 B, 2026-12-11)
26. ✅ Heat (thermal) and depth effects (§7 C, 2026-12-12; depth background blur 2026-12-16)
27. ✅ Fisheye lens effect (§7 D, 2026-12-12)
28. ✅ Manual focus (AF) slider: on the phone app too, and clearer on the PC (§8 A, 2026-12-12; focus peaking 2026-12-16)
29. ❌ Microphone off by default on phone and PC; ask for the mic permission only when it's switched on, with a
   VB-CABLE how-to; saves battery (§8 B; built 2026-12-12 and checked on the Redmi; left: the battery measurement)
30. ✅ Overlays on the PC camera: PNG, GIF, video and images on top of the picture (§8 C; first version 2026-12-12:
   card 07 with layers, anchors, size, margin, opacity; 2026-12-16: drag on the preview, rotation, speed / play once,
   chroma key, under the effects, saved with presets, the GPU pass and its 1080p60 measurement)

Dropped from the list (2026-12-04, the user's call; marked ➖ in their sections): real Pixel / Android 9-15
phones, a real low-end phone for the 720p fallback, the native Zoom and Teams apps and the Windows 10 path,
and an own "EyeX1 Microphone" driver.

## Done so far

- ✅ Phone app (Android 9+, Kotlin): Camera2 + H.264/HEVC streaming, mic audio, pairing code with lockout, mDNS discovery
- ✅ Phone: both landscape directions, rotation reported to the PC, single Start/Stop toggle, Dim screen
- ✅ Phone: Epoch design (black theme, Geist fonts, card with index tab), EyeX1 name, logo and launcher icon
- ✅ Phone: the PC's design language (2026-12-06): Midnight and Light palettes from `theme.PALETTES` (follows the
  phone's dark mode), cobalt Start / danger Stop, a brand row (logo, "Pixe11", `PHONE → PC CAMERA`), Lucide section
  headers (`01 CONNECTION`, `02 SEND TO PC`), tracked mono labels, a status dot (grey idle, amber waiting for the
  PC, cobalt with a PC, red on error), the preview as a deep well with viewfinder corners, `[ PRESS START ]` and a
  dot-grid backdrop, a themed usage-history dialog. Release build installed on the Redmi, settings kept
- ✅ PC app (Windows, Python/PySide6): decode, preview, mirror/flip/rotate, auto-rotate, all camera controls
- ✅ PC: Epoch design, cards 01–07, segmented controls, EyeX1 logo in the window, `EyeX1.exe` + Desktop/Start-menu shortcuts
- ✅ Own virtual camera named **EyeX1** (softcam-based driver, visible in Zoom/Meet/Teams/OBS), Start/Stop virtual camera button
- ✅ Sources: Phone, PC webcam, still image
- ✅ Custom 3D LUT (.cube) with strength
- ✅ 11 built-in film looks (Gold 200, Portra 400, Superia 400, Polaroid, 90s Disposable, Y2K Digicam, CineStill 800T, B&W, Instax, Faded 90s, Dreamy) with grain, vignette, glow, halation; gallery tool `pc/tools/looks_gallery.py`
- ✅ Bug hunt (Disconnect freeze, stale signals, lockout retry, pairing count), test suites (PC 330, Android unit tests)
- ✅ Project moved to its own folder
- ✅ Update notifications (2026-12-06): one `VERSION` file for both apps; the PC app (strip + Settings → Updates) and
  the phone (card) check GitHub's latest release at most every 6 h and offer What's new / Download / Skip. Guide: `docs/releasing.md`
- ✅ One PC app at a time (2026-12-11): a second launch (double-click, shortcut) brings the running window to the front
  and hands over `--connect`/`--code` (`single_instance.py`, a local socket per user); Settings → Window → "Closing
  hides Pixe11 in the system tray" (off by default) keeps the camera and mic running, Quit from the tray menu
- ✅ Listed in Windows' installed apps (2026-12-11): `install_vcam.ps1` adds "Pixe11" (version, icon) under the
  Uninstall key; its Uninstall removes the cameras and the listing (scripts kept in `C:\Program Files\EyeX1\uninstall`)
- ❌ Update notifications: Android build and unit tests (`UpdateCheckTest`) not yet run on the PC; a one-click
  in-app installer (PC zip swap, Android PackageInstaller) is not built

## Next

### 1. Collapsible cards (PC) ✅
- ✅ Put the card name in the tab next to the number (e.g. `01 Source`) instead of a separate title inside the card
- ✅ Make every card a dropdown: click the tab/header to collapse or expand, with a smooth height animation (150–200 ms, Epoch motion)
- ✅ Remember which cards are open between runs
- ✅ Tests: toggle state, persistence; screenshot check (PC suite 333 passed)

### 2. Android 9+ on any phone ✅
- ✅ Already built for Android 9+ (minSdk 28), any CPU type, no root
- ✅ Installs and opens on Samsung Galaxy S25 Ultra, Android 17 (2026-11-29; streaming tested 2026-12-03, below)
- ✅ S25 Ultra: both telephotos. Samsung's logical back camera only ever switches to the ultrawide, main and
  3× lens when zoomed (measured: never the 5× even at 10×), so the phone now also lists hidden lenses ("0:6",
  "0:7") streamed by requesting the physical lens; the PC shows them as "Tele 3×" / "Tele 5×" (verified on the
  phone: lens 7 active, picture a 5× view). Hidden lenses have fixed zoom and no tap-to-focus yet
- ➖ Test streaming on other phones (Samsung, Pixel/AOSP, other Xiaomi; Android 9, 12, 14/15)
  - ✅ Android 10 emulator (AVD `eyex1_api29`, emulated cameras, 2026-12-03): software-only `OMX.google.h264.encoder`,
    no HEVC (HELLO lists only h264), 1080p30 and 720p30 both stream at 29 fps with every frame decoded
    (`tools/probe_phone.py`)
  - ✅ S25 Ultra re-test over Wi-Fi adb (2026-12-03, debug build): 1080p30 H.264 217/217 frames decoded (hw), audio
    100 packets/s; Tele 5× (`0:7`) 1080p30 HEVC 180/180 decoded, 30 fps
    After the stall fix below: Tele 5× HEVC 359/359, back H.264 254/254, no false watchdog trip
  - ✅ Redmi Note 8 Pro, Android 11 / MIUI 12.5, MediaTek (2026-12-03, Wi-Fi adb via `adb tcpip 5555`; MIUI blocks
    `adb shell input`, so Start is tapped by hand): 1080p30 H.264 (`OMX.MTK.VIDEO.ENCODER.AVC`) 210/210 decoded,
    audio 100 packets/s; HEVC (`OMX.MTK.VIDEO.ENCODER.HEVC`) 1080p30 6 runs, all frames decoded; front camera
    1080p 223/223. HELLO: back 1080p30 H.264 / 4K30 HEVC only, front 1080p30
  - ✅ Encoder stall fix (found on the Redmi): once, the HEVC encoder sent one keyframe and then nothing (no error),
    and `MediaCodec.stop()` on it never returned. That froze the service's control thread, so audio and STATUS
    stopped too and every later client got nothing until the app was killed (jdb thread dump). Now
    `VideoEncoder.stop()` gives up after 2 s and abandons the codec (and keyframe/bitrate calls no longer hold the
    lock `stop()` needs; they still call the codec directly), and an encoder with no output for 4 s
    (`media/StallWatch.kt`, unit-tested) counts as a failed config, so the fallback chain takes over. Not
    reproduced in 6 later HEVC runs, so the watchdog has not yet fired on a real stall
  - ✅ Android 9 emulator (AVD `eyex1_api28`, Google APIs x86_64, emulated cameras, 2026-12-04): the back
    camera lists only 1280x720, so the start config came up as 720p30 H.264 on its own (the no-1080p path
    above, for real): 174/174 frames decoded at 29 fps, audio 100 packets/s; front camera 224/224 decoded.
    A 720p 6 Mbit/s re-request was confirmed only after the probe's 15 s deadline while the PC was busy
    (tests, a build and the emulator at once): to re-run on a quiet PC
  - ✅ Android 12, 14 and 15 emulators (`eyex1_api31/34/35`, 2026-12-05, debug build of master 02405ca; boot
    headless, `install -g`, tap Start, code via `run-as`, `adb forward`, `probe_phone.py` 10 s + 8 s front camera).
    Each booted in 10–12 s; HELLO lists the back camera at 720p30 only, the front at 720p/1080p30 (plus a hidden
    front lens "1:4" / "1:5"), H.264 only, so the start config came up 720p30 on its own. Back camera: 283 / 284 /
    277 frames, every one decoded, 30 fps; audio 100 packets/s. Front camera (switch_camera): 292 / 296 / 292
    decoded at ~27 fps (720p kept: the phone keeps its stream config across a camera switch). All three OK
  - ➖ Real phones: a Pixel, Android 9/10 and 12, 14/15
- ✅ Phones without HEVC / with weak encoders (2026-12-03): the start config is fitted to what the default camera's
  encoder offers (720p when 1080p is not listed); a failing config falls back to last good, then 1080p30 (or 720p)
  for that camera, then 720p30 H.264 at 6 Mbit/s, then stops; the bitrate is clamped to the encoder's range.
  HEVC is offered only with a hardware encoder, and the PC only asks for codecs in HELLO. Unit tests cover the
  chain; the 720p fallback itself has not yet run on a phone that lacks 1080p
  - ➖ Verify on a real low-end phone
- ✅ Release build
  - ✅ `assembleRelease` with signing from a gitignored `android/keystore.properties`; version 0.2.0 (code 2);
    build and sideload guide: `docs/android-release.md`
  - ✅ Keystore created (2026-12-03): `%USERPROFILE%\.eyex1\eyex1-release.jks` + `keystore.properties` there (copied
    into `android\`; back both up). First signed APK 0.2.0 built (with the stall fix), v2 signature, cert SHA-256
    `3c29f31d…`
  - ✅ Release APK runs on the Android 10 emulator (`eyex1_api29`, not debuggable): 1080p H.264 135/135 decoded,
    audio 100 packets/s
  - ✅ Release APK installed on both real phones (2026-12-03; debug build uninstalled first, settings and pairing
    code reset): S25 Ultra 1080p H.264 155/155 decoded; Redmi Note 8 Pro H.264 153/153 and HEVC 178/178, audio
    100 packets/s on both
- ✅ Battery-optimisation guide per brand: `docs/android-battery.md` (One UI, MIUI/HyperOS, ColorOS/OxygenOS, Pixel;
  menu paths from general knowledge, not checked on each phone)

### 3. Live effects panel for the virtual camera (PC card `06 Effects`; `08` until 2026-12-03) — in progress
Sliders that change the virtual camera's video in real time (not a photo editor). Order on the output:
transform → one colour table (LUT → look colour → effects colour, `colour.py`) → the look's glow, grain etc.
Colour sliders cost nothing extra per frame; spatial effects (blur, grain, lens…) are per-frame passes.
- ✅ Engine `pc/phonecam/effects.py`, card 06 (was 08) with sliders, values remembered, Reset all, double-click resets one
- ✅ Measured (1080p, this PC): effects add 3.2 ms/frame; LUT + look + effects 21.5 ms (budget 33 ms at 30 fps);
  a slider change shows after ~0.3 s (60 ms wait + ~0.25 s bake on a worker thread; latest change wins);
  with colour mix and grading in use the bake is ~0.45 s; it is still one table pass per frame
  (3.2–4.5 ms at 1080p depending on the run)
- ✅ 1080p60 with a look, by measurement (2026-12-04, after step 4b): GPU output chain 3.7 ms (mirror + colour +
  Dreamy) + d3d11va decode 4.7 + camera BGR 1.7 + preview 1.5 ≈ 11.6 ms of the 16.7 ms budget (was ~10 ms
  output path alone). Not yet run live at 60 fps from a phone
  - Live from the Redmi (2026-12-04, 1080p30 H.264 16 Mbit/s, the phone's maximum; real Pipeline, Dreamy look +
    its colour table, mirror): output chain 6.1 ms mean / 8.0 p95 on the GPU (17.6 / 19.0 on the CPU) + d3d11va
    decode 2.8 + camera BGR 1.8 + preview 1.7 ≈ 12.4 ms per frame on the GPU: fits 16.7 ms, ~30 fps held for 15 s.
    The CPU path (~24 ms) fits 30 fps but not 60
  - Live 1080p60 from the S25 Ultra (2026-12-04, H.264 20 Mbit/s over Wi-Fi, real Pipeline, GPU, mirror; the camera
    conversion is not in these numbers, add ~1.8 ms): no look (probe) 59.3 fps; Portra 400: decode 4.0 ms mean /
    5.8 p95, chain 6.4 / 9.4, preview 1.8 (every 2nd frame), ~58.5 fps; Dreamy: decode 5.9 / 8.8, chain 8.0 / 11.5,
    ~55 fps with dips to ~32. So ~16.6 ms per frame with Dreamy: at the edge, unlike the bench's 11.6 (decode 4.7)

**A. Basic light & tone**
- ✅ 1 Exposure · ✅ 2 Contrast · ✅ 3 Highlights · ✅ 4 Shadows · ✅ 5 Whites · ✅ 6 Blacks

**B. Colour control**
- ✅ 7 Temperature · ✅ 8 Tint · ✅ 9 Saturation · ✅ 10 Vibrance · ✅ 11 HSL / Colour Mix (8 bands × hue/saturation/luminance)
- ✅ 12 Colour Grading (shadows / midtones / highlights / global hue, saturation, luminance; blending, balance)

**C. Spatial effects (trimmed 2026-11-29: one slider per job, chosen to be visible on a webcam)**
Each costs time on every frame on the CPU; GPU (speed step 4 below) brings each under ~1 ms.
Built 2026-11-29 as sections "Film & light", "Detail" and "Frame" of card 08; they add to the selected look's own
effects (and work with no look); GPU and CPU paths, same result within 3 code values.
Cost per 1080p frame at 100 (GPU / CPU): Grain 1.6 / 8.9 ms · Glow 3.8 / 6.5 · Halation 4.9 / 7.4 ·
Light leaks 2.2 / 7.1 · Vignette 1.7 / 4.3 · Sharpen 1.8 / 10.1 · Clarity 1.7 / 12.0 · Chromatic aberration 1.6 / 4.8 ·
all together 6.2 / 39.6 ms · Zoom 1.7 ms. A slider change is prepared off the video thread (~0.1 s),
so the first frame after it costs ~8 ms instead of ~24 ms.
- ✅ Sharpen · ✅ Clarity (negative softens)
- ✅ Glow · ✅ Halation (its own slider instead of an option)
- ✅ Grain + Grain size (0 = Auto) · ✅ Vignette (negative = darker corners, like the recipes)
- ✅ Chromatic aberration · ✅ Light leaks (drift slowly along the top edge)
- ✅ Zoom & frame: Zoom (up to 3×), Pan X, Pan Y; tap-to-focus follows the zoom
- ✅ Aspect ratio (2026-12-04): card 02 "Aspect" (Full frame, 21:9, 2:1, 16:9, 4:3, 1:1, 9:16; remembered)
  frames the picture to that shape with black bars (limited-range black), centred; the camera keeps its size.
  The bars go on after every effect, so looks, vignette and grain never touch them, and the one-pass GPU chain
  is unchanged; a tap on a bar doesn't move the phone's focus. It masks, it doesn't rescale: 1:1 shows the
  centre square of a 16:9 picture

**Dropped from the old 54-item list (and why)**
- RGB calibration, tone/RGB/red/green/blue curves, fade, matte: the LUT, tone sliders and Blacks do this
- Split toning: colour grading's shadows + highlights do this
- Dehaze: rarely useful on a webcam; Contrast + Blacks cover most of it
- Noise reduction (3 kinds): the phone camera already denoises; good NR is 30–100 ms/frame on the CPU
- Dust & scratches, film borders: need image assets; video-call apps crop the frame edges
- Film emulation: that is the 11 looks
- Lens correction/distortion, straighten, perspective, vertical/horizontal: the phone is mounted; Rotate exists
- Lens blur, bokeh: need person detection; possible later as its own "Background blur" feature

**Presets from the slider recipes** ✅ (2026-12-03)
- ✅ Re-express the 11 looks as slider presets using the user's recipe values (Section 2 of the guide below),
  so selecting a look sets visible sliders the user can tweak and save as their own preset
- ✅ Save / load / rename user presets

**Performance target**: all sliders together keep 1080p at 30 fps, aiming for 60.

**Speed steps (no quality loss)**
- ✅ 1 One colour table for LUT + look colour + effects colour (`pc/phonecam/colour.py`): one pass instead of
  three, quantised once (smoother gradients); colour work per frame 13.6 → 4.2 ms
- ✅ 2 Faster bakes: colour evaluated at 81 luma levels (denser in the shadows) and interpolated, within 2 code
  values of the exact table; LUT and look results cached. Re-bake after a change: effects slider ~0.13 s
  (was 0.25–0.45 s), look strength ~0.14 s, LUT strength 0.05–0.17 s (0.44 s while a look is on: the look
  has to re-run on the new LUT colours), new look ~0.5 s (was 1.2 s)
- ✅ 3 Preview: already ≤960 px wide and ≤30 fps (1.6 ms); no cheaper option without a worse preview
- ✅ 4a GPU for the look's optical effects (`pc/phonecam/gpu.py`, OpenGL 3.3 via PySide6, no new dependency):
  glow blend, sharpen, vignette, grain and colour push as shaders; CPU fallback if there is no GPU or a GL
  error (status bar shows "GPU effects"). Same result as the CPU within 2 code values. Look effects per
  1080p frame 8–15 ms → 1.7–5 ms; whole output path with LUT + look + effects 18.8 → 10.1 ms
  (20.9 → 14.6 ms with mirror on); at 2160p look effects 55–62 ms → 3–5 ms. Checked in a packaged build
  (log: "GPU ready")
- ✅ 4b GPU for the rest (2026-12-04): `GpuEffects.process` runs mirror/flip/rotate and the colour table as a
  first GPU pass (texture lookups, the same bytes as `nv12_transform` + `NV12Tables.apply`: byte-exact in all
  16 mirror/flip/rotate cases, tested), then the look's effects, with one upload and one readback. Zoom and
  the 720p cap keep the CPU transform + swscale, then the GPU does colour + effects. The pipeline uses it
  whenever there is a transform, a colour table or look effects; the CPU path stays as the fallback (no GPU,
  the user's switch, a GL error); the status bar says "GPU". Per 1080p frame, `tools.bench_pipeline` on an
  RTX 3080 Ti: colour only 2.8 → 1.3 ms; colour + Dreamy 6.2 → 3.7 ms; mirror + colour + Dreamy 9.0 →
  3.7 ms; rotate 90 + colour + Dreamy 3.9 ms. Same result as the CPU within 3 code values (tested through
  the pipeline, Zoom and 720p included). Kept on the CPU on purpose: the glow maps (1/8 size, built from the
  post-colour Y, which is read back only when the look has glow or halation, so both paths match) and the
  camera's NV12→BGR (a second 6 MB readback would cost about what swscale's 1.7 ms saves, and the Windows
  camera and the preview need NV12 anyway)
- ✅ 4c Section C's spatial sliders on the GPU: already so (grain, glow, halation, light leaks, vignette,
  sharpen, clarity/soften and chromatic aberration all run in the two effect shaders, each checked against
  the CPU in `test_gpu.py`); Zoom stays on swscale
- ✅ 5 Re-measure decode on a real phone stream (d3d11va 4.8 ms incl. copy vs software 1.7 ms on a test clip)
  (2026-12-04, the Redmi's own 1080p30 H.264 16 Mbit/s stream, ~200 frames each, decode + copy to RAM: d3d11va
  2.8 ms mean / 3.2 p95, software 4.1 / 4.9. On a real stream the hardware decoder wins, so it stays the default)
- Measured before (1080p, this PC): decode 4.8 · transform 2.5–2.9 · LUT 3.1 · look 13.5–14.8 ·
  effects 2.8 · camera NV12→BGR 1.8 · preview 1.9 → worst case ~32 ms/frame
- After steps 1–3 (same run, `uv run python -m tools.bench_pipeline`, a slower run than above): worst case
  ~40 → ~31 ms; what is left is mostly the look's optical effects (~15 ms) → step 4

#### Preset recipes (from the user's guide; approximate, not official film reproductions)
| Look | Exp | Con | Hi | Sh | Wh | Bl | Temp | Tint | Vib | Sat | Tex | Clar | Dehaze | Grain/Size/Rough | Vig |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Kodak Gold 200 | +0.20 | +10 | -30 | +20 | +10 | -12 | +18 | +5 | +15 | +5 | -5 | -5 | 0 | 35/25/55 | -12 |
| Kodak Portra 400 | +0.30 | -15 | -35 | +30 | -15 | +18 | +10 | +6 | +12 | -8 | -10 | -8 | -3 | 30/25/50 | -10 |
| Fuji Superia 400 | +0.15 | +12 | -30 | +18 | +5 | -15 | -5 | -5 | +12 | -5 | +5 | +3 | +2 | 32/25/55 | -15 |
| Polaroid Vintage | +0.25 | -20 | -35 | +30 | +15 | +25 | +12 | +8 | -10 | -12 | -15 | -12 | -5 | 25/30/45 | -8 |
| 90s Disposable | +0.35 | +20 | -25 | +10 | +15 | -20 | +8 | +4 | +10 | +8 | +5 | +10 | +3 | 40/28/65 | -15 |
| Y2K Digicam | +0.40 | +25 | -15 | +10 | +20 | -20 | -8 | +3 | +20 | +12 | +10 | +12 | +2 | 12/20/35 | -8 |
| CineStill 800T | +0.10 | +25 | -45 | +20 | +10 | -25 | -12 | +10 | +12 | -5 | +5 | +5 | +5 | 40/30/60 | -20 |
| Black & White | +0.20 | +25 | -30 | +20 | +15 | -25 | – | – | – | -100 | +10 | +10 | +5 | 45/28/65 | -18 |
| Instax Pastel | +0.40 | -25 | -25 | +35 | +15 | +20 | +8 | +10 | -10 | -12 | -15 | -15 | -5 | 18/25/40 | -5 |
| Faded 90s Film | +0.25 | -20 | -30 | +30 | -10 | +30 | +10 | +3 | -15 | -15 | -10 | -10 | -5 | 38/28/60 | -12 |
| Dreamy Soft Focus | +0.35 | -25 | -20 | +35 | +15 | +20 | +7 | +8 | +5 | -8 | -25 | -25 | -8 | 20/25/40 | -10 |

Notes: exposure depends on the source; grain size and roughness are separate controls; some effects
need overlays (light leaks, dust, borders); tone curve, HSL, colour grading and RGB calibration give the
most refined results.

### 4. Next round (requested 2026-11-29) ✅
1. ✅ Hardware acceleration on/off (2026-12-03: "Hardware acceleration (GPU)" in card 02, remembered; off = the look effects run on the CPU from the next frame; greyed out when there is no OpenGL 3.3): a toggle so the user decides whether EyeX1 uses the GPU (was automatic, or
   `EYEX1_NO_GPU=1`)
2. ✅ Merge the Output and Camera cards into one (2026-12-03: card 04 "Camera & output", Output first since it works for every source; cards are now 01-06, so open/closed states start fresh for the merged cards)
3. ✅ Merge the Looks and LUT cards into one (2026-12-03: card 05 "Looks & LUT")
4. ✅ Effect presets (2026-12-03; user presets are JSON files in `%LOCALAPPDATA%\EyeX1\presets`): save the Effects card's slider settings as named presets in the app, apply them any time,
   and export/import them as files
5. ✅ Sources: videos and GIFs as well as still images (2026-12-04): the source "Image" is now "Media" and takes
   pictures, GIFs and videos (mp4, mov, m4v, mkv, webm, avi). A file with more than one frame plays on a loop,
   without sound: frames are picked by their timestamps against a clock that moves one output frame per read,
   so a GIF keeps its own per-frame delays (output 30 fps) and a video its frame rate (output = its rate,
   1-60). Settings key and source name stay "image". Known limit: the clock counts frames, not wall time, so a
   file the PC can't decode in real time (say 4K60 in software) plays slower instead of dropping frames
6. ✅ Smoother effect and zoom changes (2026-12-04): Zoom, Pan X and Pan Y ease toward the slider on every frame
   (exponential, time constant 80 ms; snaps exactly onto the target, so back at 1x the one-pass GPU path
   returns). A new colour table (LUT, look colour, colour sliders: a bake takes 0.1-0.4 s, so there are no
   in-between tables) cross-fades in over 0.25 s (smoothstep), blending the old and new chain's output. A
   look's effects fade the same way when the GPU runs them; on the CPU they switch at once (fading would run
   them twice per frame), and a colour-only fade then blends before the effects and runs them once. A change
   during a fade starts again from the previous target. Tests turn both off (`tests/conftest.py`) except the
   easing tests. Not yet watched live
7. ✅ Output quality: let the user lower the virtual camera's output to 720p (independent of the source size) (2026-12-03: card 02 Quality Source / 720p, remembered; the short side is scaled to 720 right after mirror/rotate, in the same swscale pass as Zoom, so the colour table and effects then run on the smaller frame; 1080p -> 1280x720, upright 720x1280; measured with `tools.bench_pipeline`, CPU path, Dreamy look: resize 1.8 ms, then colour + look effects + camera BGR 24.4 -> 12.7 ms per frame; checked live on the GPU: the camera gets 1280x720, six Source/720p switches with a look on, no GPU errors)
8. ✅ Phone, card 02: switch off sending the phone's audio (camera only, less load on the phone) (2026-12-03: card 02 "Send to PC" on the phone, Microphone switch, remembered; off = no recording at all (unlike the PC's mic checkbox, which sends silence); STATUS `audio:false`, and the PC disables its "Phone microphone" checkbox and shows "Mic: off on the phone")
9. ✅ Phone, card 02: switch off sending the phone's camera (mic only, less load on the phone) (2026-12-03: Camera switch in the same card; off = no encoder and the camera closed, preview included; at least one switch stays on; both apply live during a session; STATUS `video:false`, and the PC releases the virtual camera instead of holding the last frame and clears its preview. checked on the S25 Ultra over USB with a scripted client: camera off -> video stops within 1 s, STATUS `video:false`, `dumpsys media.camera` shows no active EyeX1 client, the mic keeps flowing; camera on -> CONFIG + keyframe, 30 fps again; mic off -> no AUDIO, no recording in `dumpsys audio`; mic on -> 100 packets/s again. While the camera is off the preview surface stays attached under a black cover: re-adding it right after the encoder restarts made a second camera session that killed the Qualcomm encoder)
10. ✅ Phone mic hard to find in Windows: it arrives as "CABLE Output (VB-Audio Virtual Cable)", not under an
    EyeX1/Samsung name (checked 2026-11-29: EyeX1 plays into "CABLE Input"; the "Galaxy S25 Ultra Hands-Free"
    mic is the phone's Bluetooth link). Options: show the device name in the app + a short guide, rename the
    endpoint, or an own "EyeX1 Microphone" driver
    - ✅ Device name + guide (2026-12-03): card 02 always shows which microphone to pick in Zoom/Teams/Discord
      (the real VB-Cable recording device, looked up by name, WASAPI so it isn't cut to 31 characters) and that
      "… Hands-Free" is the phone's Bluetooth link; red "VB-Cable not found" when it's missing. The status bar now
      names the recording device to pick (looked up) instead of "CABLE Input" (where EyeX1 plays)
    - ✅ Rename (2026-12-03): `pc\tools\rename_mic.ps1` renames VB-Cable's recording endpoint to "EyeX1
      Microphone (VB-Audio Virtual Cable)" (`-Restore` puts "CABLE Output" back, `-List` only shows the match).
      It sets the endpoint description through the audio property store, like Windows Sound settings: no admin
      needed here (UAC only if Windows refuses), applies at once, every app sees it. Matches only the capture
      endpoint of "VB-Audio Virtual Cable" named "CABLE Output" (Voicemeeter's are left alone); "CABLE Input",
      where EyeX1 plays, is never touched. Done on this PC; rename, re-run, restore and rename again checked.
      A VB-Cable reinstall/update brings "CABLE Output" back: run it again. The app finds the mic by its
      "(VB-Audio Virtual Cable)" suffix, because WDM-KS keeps listing the kernel pin as "CABLE Output (VB-Audio
      Point)"
    - ➖ An own "EyeX1 Microphone" audio driver
11. ✅ Settings icon at the bottom-right of the PC window: accent colour picker (red by default, any colour)
    and a Dark/Light theme switch (2026-12-04: a gear at the right of the status bar opens a settings popup;
    8 accent swatches (red first) + "Custom..." for any colour, Dark/Light, both applied live and remembered
    (`ui/theme`, `ui/accent`). `theme.py` now has a dark and a light palette; text on the accent is black or
    white by its luminance, the danger red stays red whatever the accent, and the tab/primary-button colours
    are their own tokens per palette. Checked by eye offscreen: dark + red/violet, light + blue/amber, the
    popup in both; not yet looked at in the packaged exe)
12. ✅ Usage timer: a small timer starts when the camera, the mic or both are in use, so the user sees how
    long; log the last 100 durations. PC: in the bottom-right settings; phone: in card 02 (2026-12-04)
    - "In use" = EyeX1 is delivering it: video into the virtual camera / phone audio into VB-Cable on the PC;
      a connected PC getting the camera / mic on the phone. Whether an app is actually watching can't be
      told: softcam's connected flag never resets once an app has connected
    - PC: "Camera + mic 12:34" next to the gear; the popup lists the last 100 sessions (start, what, how
      long), "Clear history"; sessions under 1 s are not logged; `usage/history` (JSON). `usage.py`, tested
    - Phone: card 02 shows the running time, "Usage history" lists the last 100 (with Clear); kept in the
      app's preferences. `UsageLog.kt`, unit-tested; not yet run on a phone
13. ✅ EyeX1 in WhatsApp and the Windows Camera app (requested 2026-11-30): they list only Media Foundation
    cameras, and EyeX1 is a DirectShow filter. Add a Media Foundation virtual camera (`MFCreateVirtualCamera`,
    Windows 11). Plan: `docs/superpowers/plans/2026-11-30-mf-virtual-camera.md`. Until then, WhatsApp Web in
    Chrome/Edge sees EyeX1
    - ✅ Phase 0 (2026-12-02): a test MF camera plays in the Camera app and WhatsApp; DirectShow apps see it
      too (as "<name> (Windows Virtual Camera)", so Windows 11 probably needs only the MF camera; checked with ffmpeg only); the media source
      must create the `Global\` buffer (unelevated apps can't); System lifetime, registered by the installer
    - ✅ Phase 1 (2026-12-02): `pc/native/eyex1-mfcam` (from VCamSample), built by `pc/tools/build_mfcam.ps1`,
      installed by `pc/tools/install_mfcam.ps1` (admin, System lifetime). "EyeX1" plays a moving test pattern in
      the Camera app and WhatsApp (NV12 1080p30); all 8 formats (NV12/RGB32, 1080p/720p, 30/60) pass the
      in-process test at the right rate. An open WhatsApp has to be fully quit once to see a new camera
    - ✅ Phase 2 (2026-12-02): the app's NV12 frames reach the Windows camera through a shared buffer the
      camera creates (`Global\EyeX1MF_Frames_v2`; `vcam.MFOutput`, sent alongside the DirectShow camera); a
      "No video" frame when the app sends nothing for 1 s; BT.709 limited declared. Measured, phone (Redmi Note 8
      Pro, 1080p30, a look) in the Windows Camera app for 5 min: 9,000 frames served at 30.0 fps, the phone
      delivered 29.6 fps; 18 frames skipped (0.2 %, bursts of phone frames) and 142 repeats (phone slower than
      30). Colours match the app preview by eye. Build/test: `pc\tools\build_mfcam.ps1`, `eyex1mftest.exe`,
      `tools/mfcam_stats.py`
    - ✅ Phase 2b (2026-12-02): a 4-slot ring served in order (frames that waited over 2.5 frame periods are
      skipped, so a burst adds no lasting delay). Same 5-min phone run: 9,000 served at 30.0 fps, 8,857 from the
      phone, **0 skipped for 4 minutes**, then 5 during one upstream stall (the app logged "decoder behind:
      dropped 4 queued packets" at that moment); before the ring it was 18
    - ✅ BT.709 everywhere (2026-12-03): the preview and DirectShow camera decoded NV12 as BT.601 (`lut.py` and
      the Windows camera use BT.709 limited), and image/webcam sources encoded RGB→NV12 as BT.601; still images
      also came out full range. All four swscale calls now say BT.709 limited; the preview of a solid red was 21
      code values off before
    - ✅ Phase 3 (2026-12-03): `build_vcam.ps1` and `install_vcam.ps1 [-Uninstall]` handle both cameras with one
      UAC prompt; Start/Stop drives both. A full uninstall/reinstall with both cameras in use leaves no stale
      camera; a DLL still loaded by an app (Brave and NVIDIA Broadcast load it just by listing cameras) is moved
      aside and deleted at reboot
    - ✅ Phase 4 (2026-12-03): Windows lets only one app at a time use a virtual camera (a second client gets
      no frames; Phone Link's virtual camera does the same), while the DirectShow camera serves several. So on
      Windows 11 both cameras are installed by default (DirectShow apps list "EyeX1" and "EyeX1 (Windows
      Virtual Camera)"); `-WindowsCameraOnly` gives one EyeX1, one app at a time. The app sends to whichever
      are installed. Checked by the user: OBS, Discord, Edge/Brave and WhatsApp show live video, and a real
      WhatsApp video call to the phone showed EyeX1 on the far end; with the Camera app on the Windows camera,
      two DirectShow captures ran at the same time
      - ➖ Native Zoom and Teams (not installed here), the Windows 10 path
14. ✅ Mascot as the logo (requested 2026-12-04): the bunny with red "X1X" goggles on black
    (`art/mascot/head-goggles-logo.webp`, the user's choice) is the logo; the full-body flat bunny
    (`figure-flat.webp`) is the small mascot art. `pc/tools/make_mascot_assets.py` builds every asset from
    `art/mascot`: PC window icon, 40 px top-left logo, `eyex1.ico` for the exe and shortcuts (16-32 px use
    the face only so X1X stays readable), the mascot over "No video" in the preview and a small mark in the
    settings popup; phone launcher icon (adaptive, with a monochrome layer for themed icons), the status
    bar notification icon, the logo next to the pairing code and the mascot over "Press Start". The
    other two images (white-background head, 3D plush) are in `art/mascot` for later. Checked offscreen on
    the PC in both themes; the phone build compiles, not yet looked at on a phone
    - ✅ Whole ears (2026-12-04): the first source cut the ear tips off. The user supplied the final logo
      with whole ears (`art/mascot/head-goggles-logo.webp`); every icon is rebuilt from it (the whole head
      on black; the Android launcher art sized so the ears stay inside a round mask; 16-32 px keep the
      face crop so X1X stays readable)
    - ✅ Vector logo (2026-12-04): traced in Affinity into `art/mascot/head-goggles-logo.svg` (27 paths, 15 KB,
      no bitmap inside; colours snapped to black, white and #f7040d; editable `.afdesign` beside it).
      Rendered at full size it matches the raster original within 1 code value on average (0.13 % of pixels,
      anti-aliased edges, differ by more than 64). `make_mascot_assets.py` now builds every icon from the SVG
    - ✅ Character turnaround sheet as a vector (2026-12-04): `art/mascot/turnaround.svg` (front, left, right,
      back; raster original `turnaround.webp`, editable `.afdesign`), traced in Affinity at edge threshold
      0.15 (817 shapes, 264 KB). It's a rendered image, so the vector is a flat-shaded version: the soft
      highlights become a few bands and the diamond grill and sparkle lose their fine detail (mean difference
      6 code values; 0.5 lost the shading, 0.05 added cracked facets without looking closer). Not used in the
      apps yet
    - ✅ New logo (2026-12-04, the user's choice): a black bunny head with a white outline, angry eyes and a
      toothy grin (`art/mascot/bunny-logo.png`) replaces the X1X-goggles bunny. `make_mascot_assets.py` builds
      every icon from it (whole head; 16-32 px and the notification icon use the eyes and grin only). It's black
      and white, so the accent no longer tints the logo (the recolour still works on red art). The goggles
      files stay in `art/mascot`, not built. Checked as a contact sheet; not yet looked at in the running apps
15. ✅ Right-hand panel clipped its rows (reported 2026-12-04; also on master): the panel's width was fixed
    when the window was built, but Qt grows a combo box to its longest entry when first shown (the preset
    list holds long look names), so the Effects card needed 507 px in a 372 px panel and every row lost its
    right edge (look names, Clear, Save as, AE). Now the panel's combos keep a fixed minimum length, the
    preset buttons sit on their own row under the list, the "⋯" button (a glyph the font lacks) reads
    "More", and the width is measured again on first show: 370 px needed, 370 px given
16. ✅ Accent everywhere + neon (requested 2026-12-04): the accent colour now drives the card tabs (outlined,
    accent text), section headings, slider values, the brand name, the usage timer, slider fill and handle,
    the gear, and the logo's "X1X" (recoloured from red at run time, top-left, window icon and settings
    popup). Section icons for each card (Source, Virtual camera, Stream, Camera & output, Looks & LUT,
    Effects) plus a timer icon were drawn in Affinity as neon line icons with an outer glow
    (`art/icons/eyex1-icons.afdesign`, exported white on transparent to `phonecam/assets/icons`) and are
    tinted with the accent, glow included. A neon glow (zero-offset accent shadow) sits on the logo, brand
    name, card tabs, Connect and the gear, and follows the accent and theme live. Body text stays neutral
    for readability. Checked offscreen in dark and light with red, violet, blue and amber; tested
    (`test_theme.py`)
17. ✅ New design language (requested 2026-12-05, adapted from a brief for another app): Midnight (deep
    charcoal `#111317`/`#17191d`) and Light (warm ivory `#f6f4ec`/`#fffdf7`) themes, cobalt `#2057d4` as the
    default accent (a saved old-default red moves to cobalt once; Red stays a swatch), Swiss/editorial type
    (large Geist wordmark, tracked uppercase Geist Mono labels for card tabs and sections), Lucide line icons
    (`phonecam/assets/lucide`, ISC) instead of the neon PNGs, a faint dot-grid backdrop, toggle switches,
    thinner sliders, and cobalt light kept for what is live (Connect, the streaming dot, the active path).
    The centrepiece is a signal path over the preview (`signal_path.py`): SOURCE → EYEX1 → OUTPUT, each
    node fed only by real state (CONFIG codec/size/fps, measured fps and Mbit/s, look, LUT, HW decode/GPU,
    output size, camera and phone mic in use), with moving dashes only while video flows. The empty preview
    shows viewfinder corners and a mono `[ NO SIGNAL ]` block. Checked offscreen at 1600×900 and 1366×768,
    Midnight and Light, idle and streaming; tested (`test_theme.py`, `test_signal_path.py`, `test_ui.py`)

### 5. Voice effects for the phone mic (requested 2026-12-11)
**2026-12-22:** the order changed: noise removal on the CPU for every PC came first; what is left is in `ROADMAP.md`.
Clean up the phone's microphone on the PC before it reaches VB-Cable, so Zoom/Teams/Discord get a clean voice.
The phone audio already arrives as 48 kHz mono 16-bit (`pc/phonecam/audio.py`), which is the rate Maxine's 48 kHz
models take. The effects run on the PC, not the phone, so the phone's load does not change.

**A. NVIDIA GPU: NVIDIA Maxine Audio Effects SDK**
- ❌ Find out which effects ship in the current SDK and which GPUs it needs (RTX cards; this PC: RTX 3080 Ti).
  Candidates: noise removal, room echo removal (dereverb), both together, and studio voice
- ❌ Check the SDK's licence: can its runtime and models be bundled in `Pixe11-windows.zip`, or must the user
  install them from NVIDIA? It may also be too big to bundle; decide the download size
- ❌ Hook it in between the phone audio and VB-Cable (Python binding or a small native DLL like the camera DLLs);
  measure the added delay and keep audio and video in sync
- ❌ PC card 02 (next to "Phone microphone"): one "Voice" choice, Off / Noise removal / Noise + echo removal, and
  one Strength slider. Greyed out with a short reason when there is no supported GPU or the SDK is missing
- ❌ Test on this PC: fan noise, keyboard, a room with echo; CPU/GPU load while the video effects run

**B. Same features without an NVIDIA GPU (AMD, Intel, no GPU)**
- ❌ CPU fallback with the same "Voice" choice, so every user sees the same controls: candidates are RNNoise
  (small, very light, noise only) and DeepFilterNet (better quality, heavier, also reduces some echo). Both are
  open source; check their licences against the MIT/GPL setup in item 10
- ❌ Pick automatically: Maxine on a supported NVIDIA GPU, else the CPU model; the status bar says which one runs
- ❌ Measure CPU load and delay on a slower PC so the fallback does not make the video stutter
- ❌ Same test clips as A; write down how close the CPU result comes to Maxine

### 6. Simpler Effects card (requested 2026-12-11) ✅ (2026-12-11; screenshots and README 2026-12-16)
Card 06 has about 60 sliders today (6 light & tone, 4 colour, 24 colour mix, 14 colour grading, 12 spatial and
frame). That is a lot for someone who just wants to look better on a call. Plan: a short **Simple** view by default,
with everything else behind an **Advanced** switch. Nothing is deleted from the engine, so looks, presets and
saved values keep working; a preset can still set hidden sliders.

- ✅ Simple view (default), plain names, about 8 sliders (`effects.SIMPLE`; Look stays in its own card):
  Look + Look strength · Brightness (Exposure) · Contrast · Warmth (Temperature) · Colour (Saturation) ·
  Sharpen · Vignette · Zoom
- ✅ Advanced view (switch in the card, remembered as `effects/advanced`): Highlights, Shadows, Whites, Blacks, Tint, Vibrance,
  Colour mix, Colour grading, Clarity, Glow, Grain + Grain size, Pan X / Pan Y, and the rarer ones below
- ➖ Candidates to remove from the UI (the user decides; nothing removed yet): Halation (close to Glow), Chromatic aberration and
  Light leaks (rarely wanted on a call), Grain size (keep Auto). Colour mix and Colour grading could fold into
  one "Colour (advanced)" section that starts collapsed
- ✅ A one-line hint under each Simple slider ("Makes the picture warmer or cooler")
- ✅ If a hidden slider is not at 0, show "Advanced settings in use" so the picture never changes for no
  visible reason; Reset all still resets everything
- ✅ Update the tests, the screenshots (`pc/tools/screenshots.py`) and the README feature table (2026-12-16: the
  shots re-rendered, a new `effects.png` of card 06's Simple view in the README; the table names the Simple
  sliders and adds Effects, Overlays and Photo and record rows)

### 7. More features (requested 2026-12-11) ✅ (2026-12-12; depth background blur 2026-12-16)
New effects go in the same chain as the others (`pipeline._transformed`), on the GPU first with a CPU fallback,
and each must keep 1080p at 30 fps (aim 60). They are styles, so each one is a single switch or choice in the
Simple view (§6), with its settings shown only while it is on. Done: the Simple view shows Heat, ASCII, Lens and
Depth, each with its settings only while on; they do not count as "Advanced settings in use".

**A. ASCII live effect** ✅ (2026-12-12)
- ✅ Turns the picture into text characters, live: each cell of the frame becomes one character picked by brightness
- ✅ Settings: cell size (character size), character set (Classic ` .:-=+*#%@`, Blocks `░▒▓█`, Binary `01`, Custom
  text box), colour (original colours / one colour / green terminal / the accent), background (black / transparent
  to the picture / custom colour), invert, contrast boost
- ✅ GPU: one shader pass with a glyph atlas texture (Geist Mono, already bundled); CPU fallback renders it at
  cell resolution, so it stays cheap. Goes after the colour table and before the aspect bars
- ✅ Presets: "Matrix", "Typewriter", "Colour ASCII"; savable like the other presets
- ✅ Tests: the same picture gives the same bytes on GPU and CPU (`test_gpu.py`, 18 cases incl. cells cut by the
  edges). Measured per 1080p frame (`tools/bench_pipeline.py`): GPU 1.8–2.1 ms, CPU 4.9–7.1 ms (16 ms with the
  dimmed picture behind)

**B. Photo and record buttons (bottom centre of the preview)** ✅ (2026-12-11)
- ✅ Two round buttons centred under the preview, like a phone camera app (`capture_bar.py`): **Photo** (Lucide
  camera icon, a short white flash on the preview) and **Record** (red dot, turns into a red stop square with the
  running time beside it). Click sound: ➖ not added
- ✅ They save the camera output (after every effect, aspect bars included: the same picture apps get), not the
  raw phone picture: `Pipeline.take_photo` / `set_recorder` take each frame right after the virtual camera
- ✅ Photo: PNG at full output size (BT.709 limited range converted to full-range RGB). Record: MP4, H.264 + AAC
  48 kHz mono from the phone mic (no audio track for a webcam or media source), at the output size; frames are
  stamped when they arrive (ms time base), a size change mid-recording is scaled to the first size
  (`capture.py`). Saved to `Pictures\Pixe11` / `Videos\Pixe11` (Windows' own folders, so a Pictures folder moved
  to OneDrive is followed), changeable in Settings -> "Photos & videos · saved to" (Change... / Open, remembered
  as `capture/photos_dir`, `capture/videos_dir`). The line under the buttons says what was saved, with "Open
  folder" (Explorer with the file selected)
- ✅ Recording never slows the live camera: frames are copied into a queue of 8 (0.7–0.8 ms per 1080p frame) and
  one encoder thread does the work; when it falls behind, frames are left out of the file (counted, shown after
  saving), never out of the camera. Encoder: the first that opens of NVENC, AMF, Quick Sync, x264 (veryfast;
  ultrafast above 1080p30). Measured 1080p60 for 5 s on random noise, the worst case for an encoder, with the full
  test suite running: NVENC 299/300 frames, x264 ultrafast 300/300 (veryfast kept only 136/300)
- ✅ Greyed out when no video is flowing; a running recording can always be stopped, and Disconnect or quitting
  finishes the file. F9 photo, F10 record. A recording that got no frames reports it and leaves no file
- Tests: `test_capture.py` (PNG colours, H.264 + AAC file, scaling, encoder fallback, drops, empty recording),
  `test_pipeline.py::test_photo_and_recorder_get_the_output_frames`, `test_ui.py` capture tests (fake phone ->
  photo + video with audio -> disconnect while recording)

**C. Heat and depth effects** ✅ (2026-12-12; background blur 2026-12-16)
- ✅ Heat (thermal camera look, `heat.py`): brightness mapped to a heat palette (black → purple → red → yellow → white;
  also Ironbow, Rainbow, White-hot, Black-hot). It is a colour function, so it bakes into the one colour table and
  costs nothing extra per frame. Settings: palette, range, blend with the original. It is a look, not real
  temperature: say so in the hint
- ✅ Depth (`depth.py`): Depth Anything V2 Small fp16 (Apache-2.0, 50 MB, downloaded on first switch-on after a
  question, sha256 checked). Measured on an RTX 3080 Ti: model 5.5 ms on the GPU (DirectML, 364×210, fixed input
  size), 65 ms on the CPU (266×154); depth pass per 1080p frame 2 ms GPU, 21 ms CPU; video stays at 30 fps with
  Depth fog either way (maps at 15/s GPU, 10/s CPU, smoothed). ONNX Runtime with DirectML, so it works on NVIDIA,
  AMD and Intel GPUs; the CPU is the fallback
- ✅ Depth uses: "Depth view" (depth shown as colours, near = warm, far = cool), "Depth fog" (far parts fade into
  a colour) and ✅ "Background blur" (2026-12-16; the idea from §3's dropped list): far parts go soft, near ones
  stay sharp. Settings: Distance (where the background starts) and Blur (0..100 = level 2..5 of a half-size
  chain). The levels are our own shader passes (2 x 2 means) sampled with integer bilinear taps and mixed by the
  fraction, so the CPU copy (`depth.blurred`) is within 2 code values (driver mipmaps differed by up to 30 at
  odd level sizes). Measured at 1080p: GPU 1.6-1.7 ms (fog 1.2 ms); CPU 52 ms (row stripes over threads)
- ✅ Check the model's licence before bundling, and the download size it adds

**D. Fisheye lens effect** ✅ (2026-12-12)
- ✅ Barrel distortion like a fisheye / GoPro lens: Strength (negative = pincushion), Zoom-to-fill (no black
  corners) or Circle (round frame with black outside)
- ✅ GPU: one remap in the first shader pass (about 1.3 ms per 1080p frame) (texture lookups, near free); CPU fallback with a precomputed map,
  rebuilt only when the slider changes. Works with Zoom & Pan and the aspect bars
- ✅ Tap-to-focus must map through the distortion so the phone focuses where the user tapped

### 8. More features, second list (requested 2026-12-11) ❌

**A. Manual focus (AF) slider**
Today the PC has it (card 04 -> Phone camera -> Focus: **Auto** switch + slider, `focus_distance{diopters|null}`),
greyed out on fixed-focus lenses; the phone app has no focus control of its own.
- ✅ Phone app: a Focus slider on the phone's camera screen (Auto / manual), the same `focus_distance` the PC sends;
  both stay in sync through STATUS (`focus_diopters`), so moving one moves the other. Phone card 03 Focus
  (Autofocus switch + slider, linear in diopters); the PC mirrors STATUS unless the user changed it there in the
  last 2 s
- ✅ Show the distance in words, not diopters: "10 cm ... 1 m ... ∞" (1 / diopters), with Auto as its own position
- ✅ Smooth: send at most ~15 changes a second while dragging (66 ms on the phone, debounced on the PC); the lens
  moves at Camera2's own pace (no extra easing)
- ✅ Remember the focus per camera (lens) on the phone: each lens opens with its last setting, Auto or a distance
  (`Focus.kt`, prefs `focus_<lens id>`), also for a new client
- ✅ Optional: focus peaking on the PC preview (edges in focus tinted) while the slider moves, to see what is sharp
  (2026-12-16, `peaking.py`): the sharpest luma edges in the accent colour, on the preview only, while the Focus
  slider moves and 1.5 s after; 7.7 ms per 960x540 preview frame
- ✅ Checked on the Redmi (2026-12-12, release build): the phone's slider set 8 dpt / "13 cm" and STATUS said 8;
  the PC's `focus_distance{2}` moved the phone's card to "50 cm"; a reconnect kept the lens's 8 dpt
- ✅ Check on the S25 Ultra's hidden lenses (2026-12-16, 0.4.0 release build, over wireless adb): HELLO lists 0 Back
  (10 dpt, zoom 0.6-10), 1 Front (5), 2 Ultrawide 0.6× (20), 3 Front 1.2× (5) and the hidden 0:6 Tele 3× (2.5 dpt:
  40 cm) and 0:7 Tele 5× (1.25 dpt: 80 cm), so Focus shows on every lens. `focus_distance` on 0:7 (1 dpt), 0:6
  (2 dpt) and 2 (15 dpt) came back in STATUS `focus_diopters`, null (autofocus) too, at 30 fps; ✅ the Redmi (2026-12-16, 0.4.0 release build,
  LineageOS): HELLO lists Back (`focus_min_diopters` 10, so Focus shows, down to 10 cm) and Front (null:
  fixed-focus, Focus stays hidden); no hidden physical lenses on this build

**B. Microphone off by default (phone and PC)**
The phone mic is on today: the phone records and sends audio as soon as it streams. Off by default saves battery
and only asks for what the user wants.
- ✅ Phone: card 02 "Send to PC" -> Microphone starts **off** on a new install (an existing install keeps its choice:
  a new install is one never updated, `firstInstallTime == lastUpdateTime`; `Sending.kt`)
- ✅ Phone: don't ask for RECORD_AUDIO at first start; ask when the user turns the Microphone on. Before the system
  prompt, a short sheet: "To use this phone as a PC microphone, install VB-CABLE on the PC (vb-audio.com/Cable),
  then pick "Pixe11 Microphone" in Zoom/Teams/Discord." Denied -> the switch goes back off with a hint; "Don't ask
  again" -> a button to the app's settings page
- ✅ PC: card 03 "Phone microphone" starts **off** (then remembered, `audio/phone_mic`); turning it on checks for VB-CABLE: missing -> a short how-to with
  the download link and "Rename the mic" (`rename_mic.ps1`), and the switch stays off until it is found
- ✅ PC -> phone: turning the PC switch on while the phone's mic is off asks the phone to turn it on (`mic{on}`);
  the phone shows the permission flow if it has none yet; both sides show the same state (STATUS `audio`)
- ✅ Checked on the Redmi (2026-12-12, release build over 0.3.0): an updated install keeps the mic on; switching it on
  without the permission shows the VB-CABLE sheet, then Android's prompt; "While using the app" turns it on, a final
  "Don't allow" shows "Microphone is blocked" -> Open settings (App info); the PC's `mic{on}` with the phone's mic off
  turned it on (STATUS `audio` false -> on, ~100 audio packets/s), and without the permission showed the sheet and
  kept `audio:false`. The new-install default (off) is covered by `SendingTest` only: checking it needs an uninstall
- ❌ Measure the battery saving on the S25 Ultra and the Redmi: 30 min of 1080p30 with and without the mic
- ✅ Protocol stays compatible: an older PC or phone that expects audio just gets none (STATUS `audio:false`,
  already handled); `protocol.md` documents the default

**C. Overlays on the camera (PC)**
Pictures on top of the camera picture, for a logo, a frame, a name tag, an animated sticker or a looping video.
- ✅ An "Overlays" card: add PNG / JPG / WebP / GIF / MP4 / WebM / MOV files; a list of layers (show/hide, reorder,
  remove); the list is remembered (card 07, `overlay_panel.py`, `overlays/layers`; a file that can't be opened is
  named under the list)
- ✅ Each layer: position (9 anchors), size (% of the frame width), margin, opacity; PNG / WebP / GIF transparency kept;
  GIFs and videos loop at their own speed
- ✅ Per layer (2026-12-16): drag it on the preview (an offset from its anchor, saved when the drag ends; picking a
  position resets it), rotation (-180..180°, bilinear on premultiplied colour, quarter turns exact), speed
  (0.25-4×) and "Play once" for GIFs and videos (the last frame stays), chroma key (green or blue screen, with an
  amount and spill removal). Measured: a full-frame 1080p video keyed plays 27 of 30 fps on its thread; turned
  by 15° it uses the nearest pixel (boxes over 1 MP) and plays ~18 fps; a 20% logo turns in ~5 ms once
- ✅ Where in the chain: after every effect (colour table, look, depth, ASCII), so a logo keeps its colours, and before
  the aspect bars (`Pipeline._transformed`); ✅ an option per layer "Under the effects" (2026-12-16): blended
  after the transform and Zoom, before the colour table, so the look applies to it; it takes the CPU-transform
  route like Zoom (the GPU then does colour + effects)
- ✅ CPU for now (`overlay.py`): each GIF / video plays on its own thread, which also converts each new frame to
  NV12 + alpha at the layer's size, so the video thread only blends the layer's rectangle (integer maths, the layer's
  half precomputed, an opaque layer copied, big layers in row stripes over threads). Measured at 1080p (with the full
  test suite running alongside): a 20% PNG logo 0.5 ms; logo + GIF + a full-frame 1080p video at 50% opacity 7.8 ms
  mean, spikes to ~18 ms (p95) while the player converts
- ✅ GPU (2026-12-16): the layers are drawn inside the GPU chain's one job (`gpu.GpuEffects._overlay_pass`), 4
  per draw, with the CPU blend's integer maths, so the result is the CPU's bytes exactly (`test_gpu.py`); layers
  on top after the effects, layers under the effects between the transform and the colour table (the one-pass
  chain stays). A layer's frame is uploaded only when it changes; its (Y, alpha) texture is made on its player
  thread. With Depth or ASCII on, or while a colour change fades, the CPU blend still does it
- ✅ Mirror: overlays are never mirrored (text stays readable) even when the picture is
- ✅ Photos and recordings include the overlays (they take the output frame); ✅ saved with presets
  (2026-12-16; JSON key `overlays`, optional: a preset without layers leaves the current ones alone)
- ✅ Measure (2026-12-16, `tools/bench_overlays.py`: the whole chain at 1080p, 60 frames/s, Portra 400 + Mirror;
  RTX 3080 Ti): no overlays 8.5 ms mean (2.3% of frames over 16.7 ms); logo + GIF + full-frame 1080p video at 50%
  on top 11.1 ms (2.0% over; 13.0 ms and 6% before the GPU pass); the same with the logo under the effects
  12.3 ms (3.0% over; 17.8 ms and 60% before). The CPU alone takes 19 ms without overlays, so 1080p60 needs the
  GPU anyway
