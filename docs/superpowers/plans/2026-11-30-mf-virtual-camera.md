# EyeX1 as a Media Foundation camera (WhatsApp, Windows Camera app)

**Problem.** EyeX1 is a DirectShow filter (softcam fork, `pc/native/eyex1-cam`). Apps that list cameras
only through Media Foundation / the Windows Frame Server never see it: WhatsApp for Windows and the
Windows Camera app. Zoom, Meet/Chrome, Teams, Discord and OBS see it today.

**Fix.** Windows 11 (build 22000+) lets an app register a software camera with `MFCreateVirtualCamera`.
The camera is a COM DLL that implements `IMFMediaSourceEx` (+ `IMFMediaStream2`, `IKsControl`); the
Frame Server service loads it and serves it to every Media Foundation app.

**Starting point.** Simon Mourier's VCamSample (github.com/smourier/VCamSample, MIT): a minimal
`MFCreateVirtualCamera` media source + registering app. Check it is still current, then adapt rather
than write the COM interfaces from memory.

## Phase 0: checks before building (each pass/fail, write the result here)

1. ❌ **WhatsApp lists Media Foundation cameras only.** Build VCamSample as is, start its camera, and check
   whether WhatsApp lists it. If not, stop: the cause is something else. The Windows Camera app behaves
   like WhatsApp and is the test client for later phases.
2. ❌ **Do DirectShow apps see a Media Foundation virtual camera?** With VCamSample running, check Zoom,
   OBS and Chrome. The answer decides phase 4: if yes, the MF camera can replace the softcam filter on
   Windows 11 (softcam stays for Windows 10, where `MFCreateVirtualCamera` doesn't exist); if no, both
   stay and must not show up as two identical "EyeX1" entries.
3. ❌ **Who creates the shared frame buffer.** The DLL runs in the Frame Server service (session 0, LOCAL
   SERVICE), not in the app's session. softcam's mapping and mutex names are per-session, so the service
   can't see them. `Global\` names need `SeCreateGlobalPrivilege`, which (to verify) an unelevated app
   lacks but LOCAL SERVICE has. Likely answer: the media source creates `Global\EyeX1...` objects with a
   DACL that lets interactive users write, and the app opens them. Confirm by experiment.
4. ❌ **Session or System lifetime.** Session: the camera exists while the EyeX1 app holds it (no admin,
   but it vanishes when the app closes). System: registered once by `install_vcam.ps1` (admin), survives
   reboots, needs `Remove()` on uninstall. Pick one; System matches today's install-once behaviour.

## Phase 1: test-pattern camera

- New project `pc/native/eyex1-mfcam/` (VS 2022, x64), DLL `eyex1mfcam.dll`, own CLSID.
- Media source with one NV12 stream, 1920×1080 / 1280×720 at 30 and 60 fps, serving a moving test pattern.
- A small registering exe (or the install script) calls `MFCreateVirtualCamera` + `Start`.
- **Done when:** "EyeX1" shows a moving pattern in the Windows Camera app and in WhatsApp's camera picker.

## Phase 2: real frames

- Shared buffer per Phase 0.3, carrying **NV12** (the pipeline is NV12 end to end, so the ~1.8 ms
  NV12→BGR step the current camera needs goes away).
- Reuse softcam's frame counter, `waitForNewFrame` and watchdog logic (`softcamcore/FrameBuffer`,
  `Watchdog`): when the app isn't sending, show the same "no signal" frame as the DirectShow camera.
- `pc/phonecam/vcam.py`: a second sender for the MF buffer, chosen at runtime; tests with a fake buffer.
- **Done when:** the phone's video with a look plays in the Camera app at 1080p30 with no dropped frames
  over 5 minutes, and `uv run pytest -q` passes.

## Phase 3: install and app integration

- `build_vcam.ps1` builds both DLLs; `install_vcam.ps1` copies, registers (and starts, for System lifetime)
  the MF camera; `-Uninstall` removes it. The DLL folder must be readable by LOCAL SERVICE and ALL
  APPLICATION PACKAGES.
- PyInstaller build picks up the new sender; the Start/Stop virtual camera button drives both.
- **Done when:** a clean install/uninstall cycle on this PC leaves no stale camera and no locked files.

## Phase 4: one camera, real call

- Per Phase 0.2: on Windows 11 either drop the DirectShow filter or give the two distinct roles, so apps
  list exactly one EyeX1; Windows 10 keeps the DirectShow camera.
- **Done when:** a real WhatsApp video call shows EyeX1, and Zoom, Meet/Chrome, Teams, Discord and OBS
  still do. Update README (camera section) and ROADMAP with the results.
