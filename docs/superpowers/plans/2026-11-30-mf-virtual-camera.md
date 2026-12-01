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

1. ✅ **WhatsApp lists Media Foundation cameras only.** Build VCamSample as is, start its camera, and check
   whether WhatsApp lists it. If not, stop: the cause is something else. The Windows Camera app behaves
   like WhatsApp and is the test client for later phases.
2. ✅ **Do DirectShow apps see a Media Foundation virtual camera?** With VCamSample running, check Zoom,
   OBS and Chrome. The answer decides phase 4: if yes, the MF camera can replace the softcam filter on
   Windows 11 (softcam stays for Windows 10, where `MFCreateVirtualCamera` doesn't exist); if no, both
   stay and must not show up as two identical "EyeX1" entries.
3. ✅ **Who creates the shared frame buffer.** The DLL runs in the Frame Server service (session 0, LOCAL
   SERVICE), not in the app's session. softcam's mapping and mutex names are per-session, so the service
   can't see them. `Global\` names need `SeCreateGlobalPrivilege`, which (to verify) an unelevated app
   lacks but LOCAL SERVICE has. Likely answer: the media source creates `Global\EyeX1...` objects with a
   DACL that lets interactive users write, and the app opens them. Confirm by experiment.
4. ✅ **Session or System lifetime.** Session: the camera exists while the EyeX1 app holds it (no admin,
   but it vanishes when the app closes). System: registered once by `install_vcam.ps1` (admin), survives
   reboots, needs `Remove()` on uninstall. Pick one; System matches today's install-once behaviour.

### Phase 0 results (2026-12-02, Windows 11 build 26300)

VCamSample at commit `58b6d4b` builds with VS 2022 Build Tools if you pass `-p:PlatformToolset=v143`
(upstream targets v145). This PC's NuGet config has no package sources, so restore needs nuget.org passed
explicitly, or the two .nupkg files fetched by hand. It was registered from `C:\Program Files\EyeX1-test`.
A small console registrar (`MFCreateVirtualCamera` + `Start`, hold, `Remove`) reported every HRESULT.

1. ✅ The MF camera "EyeX1 Test" shows the moving pattern in the Windows Camera app (it negotiated NV12) and in
   WhatsApp (Settings → Video & voice), which is a WebView2 app. So an MF camera fixes WhatsApp.
2. ✅ (provisional: ffmpeg only; check Zoom, OBS, Chrome and Teams in Phase 4) DirectShow apps see it too: ffmpeg `-f dshow` lists "EyeX1 Test (Windows Virtual Camera)" and captures
   moving frames. Windows adds the " (Windows Virtual Camera)" suffix. On Windows 11 the softcam filter would
   be a second, duplicate EyeX1, so Phase 4 should drop it there and keep it for Windows 10.
3. ✅ An unelevated user can't create `Global\` objects (`MemoryMappedFile.CreateNew("Global\…")`
   → access denied). So the media source, running as LOCAL SERVICE in Frame Server, has to create the
   `Global\EyeX1…` mapping and events with a DACL that lets interactive users (IU) read and write, and the app
   opens them. `sc qprivs FrameServer` is empty (no trimmed privilege list), so LOCAL SERVICE keeps
   SeCreateGlobalPrivilege. Confirmed with the Phase 1 DLL: inside Frame Server the source creates
   `Global\EyeX1MF_Probe` (DACL SY/LS/IU, full access), and an unelevated PowerShell opens it, reads 30 frames
   per second from its counter, and writes to it.
4. ✅ System lifetime: `MFCreateVirtualCamera(System, AllUsers)` + `Start` fails unelevated (0x80070005) and
   leaves nothing behind, so it belongs in `install_vcam.ps1` (admin), the same install-once model as today.
   With Session lifetime, killing the registering process removes the device cleanly with no stale entry.
   Decision: **System**, registered and removed by the install script. Confirmed with Phase 1: the camera
   persists after `eyex1mfreg install` exits, a second install still leaves one EyeX1, and `uninstall` from a
   fresh process removes it.

Also found:
- The sample doesn't pace its frames: it produced 223–501 fps. EyeX1's source must pace to the negotiated rate.
- No VCamSample issue mentions the README's "Teams preview works but the far end sees nothing" note. Check a
  real call in Phase 4 (WhatsApp and Teams).

## Phase 1: test-pattern camera

- New project `pc/native/eyex1-mfcam/` (VS 2022, x64), DLL `eyex1mfcam.dll`, own CLSID.
- Media source with one NV12 stream, 1920×1080 / 1280×720 at 30 and 60 fps, serving a moving test pattern.
- A small registering exe (or the install script) calls `MFCreateVirtualCamera` + `Start`.
- **Done when:** "EyeX1" shows a moving pattern in the Windows Camera app and in WhatsApp's camera picker.

### Phase 1 results (2026-12-02)

- `pc/native/eyex1-mfcam/`: VCamSampleSource adapted. Changes:
  - own CLSID `{31CE3E79-FA45-4445-AC75-A9C3BE13BC5B}`;
  - NV12 (default) and RGB32 at 1920×1080 and 1280×720, each at 30 and 60 fps, with frames paced to the
    negotiated rate;
  - two upstream bugs fixed: a restart with a new format now sends `MEUpdatedStream` (clients used to hang),
    and the CPU path sets the buffer's current length (it used to report too little data);
  - `EYEX1_MF_TRACE=<file>` copies the trace to a file.
- `pc/tools/build_mfcam.ps1`: builds the DLL and the tools into `pc\vcam\mf\`, fetching the two NuGet
  packages from nuget.org when missing. `pc/tools/install_mfcam.ps1 [-Uninstall]` (admin) stops Frame Server
  so no DLL stays locked, copies to `%ProgramFiles%\EyeX1\mf`, runs `regsvr32` and `eyex1mfreg install`.
- `eyex1mftest.exe` (in process, no admin): all 8 formats ✅, with the right buffer size and 30.0/60.0 fps measured.
- ✅ ffmpeg `-f dshow` through Frame Server: "EyeX1 (Windows Virtual Camera)", 1080p, exactly 30 frames/s.
- ✅ Windows Camera app: "EyeX1" shows the moving pattern, NV12 1920×1080 at 29–30 fps. Frame Server gave the
  source no D3D manager, so it uses the CPU path.
- ✅ WhatsApp (after a full quit and restart): "EyeX1 (Windows Virtual Camera)" is listed and shows the moving
  pattern. An already-running WhatsApp keeps its camera list until it is fully quit (it keeps running in the tray).
- The elevated ffmpeg also lists softcam's "EyeX1" next to "EyeX1 (Windows Virtual Camera)". That's the
  duplicate Phase 4 has to remove.

## Phase 2: real frames

- First, fix the upstream bug in `MediaStream::SetStreamState`: `if (_state = value)` assigns instead of
  comparing, so `SetStreamState(RUNNING)` returns S_OK without starting. After a `STOPPED`, the next
  `AllocateSample` fails. `eyex1mftest` doesn't call `IMFMediaStream2::SetStreamState`, so add that to it.
  Fixed with Phase 2's first install, to avoid an extra UAC prompt.
- The frame generator's D3D path (render to a texture, then the Video Processor MFT to NV12) has never run:
  Frame Server gave both clients (Camera app and dshow) no D3D manager. Frames arrive as NV12 from the shared
  buffer, so drop that path rather than keep code nothing has tested.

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
