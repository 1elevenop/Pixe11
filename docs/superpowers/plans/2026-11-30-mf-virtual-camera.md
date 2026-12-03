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

### Shared buffer design (Phase 2)

`Global\EyeX1MF_Frames_v2`: created by the media source (inside Frame Server; Phase 0.3), DACL SY/LS/IU, a fixed
size: a 4 KB header plus 4 slots of 1920×1080 NV12 (12,445,696 bytes; v1 had 2 slots). The app opens it with ctypes
(`OpenFileMappingW` + `MapViewOfFile`; no DLL needed) and keeps its handle, so the mapping outlives a source
instance; a new source instance gets the same object back (`ERROR_ALREADY_EXISTS`, which ignores the size
and DACL passed). The layout version is in the **name**, so a reinstalled DLL with a new layout never inherits
an old object from an app still running. `EYEX1_MF_MAPPING` overrides the name (a `Local\` name for tests).

Header (u32, offsets in bytes):
- source writes: 0 `magic` 'EYX2', 4 `version` 2, 8 `total_size`, 12 `header_size` 4096, 16 `slot_size`,
  20 `req_width`, 24 `req_height`, 28 `req_fps` (the type the client negotiated), 32 `served`, 36 `repeats`
  (the same frame served again), 40 `gaps` (`frame_id` jumped by more than 1), 44 `source_pid`
- app writes: 48 `app_pid`, 52 `latest` (slot 0–3), 56 `frame_id` (+1 per published frame, frame n goes to
  slot n % 4); slot i header at 64 + 32·i: `seq` (odd while writing), `width`, `height`, `frame_id`, then
  u64 `qpc` at +16 (QueryPerformanceCounter when written: one clock for all processes; Python's
  `perf_counter` uses it)
- data: slot i at `header_size + i · slot_size`, NV12 with stride = width

App write order: slot `seq` odd → Y and UV planes (plane by plane) → width, height, frame_id, qpc → `seq` even →
header `frame_id` → `latest`. The app always writes the requested size: if its frame differs it scales and
letterboxes with swscale (usually it already matches: 1080p). So the source only copies; no scaling happens in
the service.

Source: checks the real mapped size (`VirtualQuery`) against `total_size`. Then it reads the slot's `seq` with
acquire ordering, copies, and re-reads `seq`. It serves frames in order (`last_id + 1`, … up to the newest, from their slots)
and otherwise the latest. So the four slots act as a jitter buffer: bursts of up to 3 frames, and an app and
a client at the same rate on different clocks, neither skip nor repeat frames. A frame that has waited over
2.5 frame periods is skipped, so a burst never adds lasting delay. A frame older than 1 s by its
`qpc` gets the no-signal frame (drawn once with D2D at the negotiated size and cached as NV12). Ageing by the
source's own clock failed in testing: after a pause with no client pulling frames, an old frame looked new. A
`Start` drops the last good frame and ignores frames written before it. Everything the app writes is
untrusted, because the source runs in a service and any local user can write the mapping. So it checks `latest`
< 4, that `width`/`height` equal the request, and that `seq` is even and unchanged across the copy; anything
else gets the last good frame, or no-signal. A forged `qpc` can only make the app's own content look fresh.

"No dropped frames": with the app and the client both at 30 fps, `gaps` stays 0 over 5 minutes. At a client
rate of 60 fps about half the frames are repeats, by design.

Formats: NV12 only from Phase 2. The RGB32 types go: their only producer was the test pattern, and the
clients tested so far (Camera app, WhatsApp, dshow/ffmpeg) all took NV12.

In-process test (`eyex1mftest`, `Local\` mapping, no admin), 2026-12-02: ✅ all checks at every format:
- no-signal before the app writes and 1 s after it stops;
- 150/150 app frames at 30.0 / 60.0 fps, 0 gaps;
- a bad slot index, a slot left mid-write, and a wrong size are never served, and the source recovers on the
  next valid frame.
`SetStreamState` is fixed (`==`). The probe mapping, the RGB32 types and the D3D generator path are gone.

App side (`pc/phonecam/vcam.py`): an `MFOutput` (`send` / `close` / `device`), used when
`%ProgramFiles%\EyeX1\mf\eyex1mfcam.dll` exists. A small fan-out object with the same interface sends each
frame to it and to the existing softcam `VirtualCamOutput`, each failing on its own, so `pipeline.py` doesn't
change and existing Zoom setups keep working until Phase 4. When the mapping doesn't exist yet (no client has
opened the camera), `send` retries the open at most every 0.5 s and is otherwise a no-op, not an error
(device text "EyeX1 (no app using it)"). A wrong magic or version means close the mapping and reopen it later.

### Phase 2 results (2026-12-02)

- ✅ Through the real Frame Server (ffmpeg client and a Python sender): 210 frames sent, 210 served, 0 gaps,
  1 repeat. Captures show the app's frames, and the "No video" frame before the sender started.
- ✅ Colour: the media types declare BT.709, limited range (`MF_MT_YUV_MATRIX`, `MF_MT_VIDEO_NOMINAL_RANGE`,
  primaries, transfer), matching `pc/phonecam/lut.py`. The Camera app and the app preview match by eye on a
  saturated green. Found along the way (pre-existing, not the Windows camera): the preview and the DirectShow
  camera convert NV12→RGB with swscale's default BT.601.
- Phone run, 5 min (Redmi Note 8 Pro, H.264 1080p30, a look on, the Windows Camera app at 1920×1080@30,
  `tools/mfcam_stats.py 30 300`): 9,000 served (30.0 fps), the phone delivered 8,877 (29.6 fps), 142 repeats,
  **18 gaps** (0.2 %). Drift explains none of them (the phone was the slower side): they come from phone
  frames arriving in bursts, where 3 frames land within one 33 ms tick and 2 slots hold only one extra. So the
  done criterion "no dropped frames" wasn't fully met, hence Phase 2b.
- ✅ Phase 2b, the 4-slot ring (layout v2): `eyex1mftest` adds two checks, both pass: a burst of 3 frames is
  served in order with no gap, and frames that waited behind a burst are skipped. The same 5-min phone run:
  9,000 served (30.0 fps), 8,857 from the phone, 148 repeats, **0 gaps for 4 minutes**, then 5 during one
  upstream stall (the app logged "decoder behind: dropped 4 queued packets" at 03:24:03 and 03:24:04,
  inside that 30 s window). Those 5 are the latency cap working, not camera loss. `uv run pytest -q`:
  397 passed, 2 skipped.
- The app's `vcam/enabled` setting was off on this PC. With it off, neither camera gets frames.

Phase 4 checklist addition: Zoom, OBS, Teams and Discord must take NV12 through the Windows bridge once
softcam is gone. If one doesn't, add a YUY2 or RGB32 type converted in the source.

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

### Phase 3 results (2026-12-03)

- `install_vcam.ps1 [-Uninstall]` is the one entry point: one UAC prompt, then the DirectShow camera and (build
  22000+) `install_mfcam.ps1`. The elevated run writes a transcript that the unelevated caller prints, so its
  output isn't lost with its window. `build_vcam.ps1` builds both.
- Fixed on the way: `regsvr32` is a GUI program, so `& regsvr32 /u` didn't wait (now `Start-Process -Wait`); the
  MF uninstall printed "uninstalled" even if its folder stayed (now it throws).
- A loaded DLL can't be deleted but can be renamed: it is moved to `*.old` and scheduled with
  `MoveFileEx(DELAY_UNTIL_REBOOT)`. PowerShell passes `$null` to a `string` parameter as `""`, so the call
  needs `[NullString]::Value` (error 3 otherwise). The folder is scheduled after its files; if a reinstall
  fills it again, the reboot delete of the non-empty folder just fails.
- `eyex1cam.dll` is loaded by more than camera users: Brave, NVIDIA Broadcast and the Claude app had it mapped
  just from listing cameras. So the moved-aside path is the normal case, not an edge case.
- The cycle, with the DirectShow camera captured by ffmpeg, the Windows camera captured by ffmpeg and a sender
  writing to both:
  - uninstall: exit 0; both CLSIDs gone, no EyeX1 virtual camera device (the other `SWD\VCAMDEVAPI` device is
    Phone Link's), the dshow list shows no EyeX1; `eyex1cam.dll` moved aside and scheduled, mf folder deleted.
  - reinstall: exit 0; both CLSIDs back, one "EyeX1" and one "EyeX1 (Windows Virtual Camera)", the mf folder
    readable by Users and ALL APPLICATION PACKAGES; ffmpeg captured both (Windows camera at 30.0 fps).
- Only Frame Server loads `eyex1mfcam.dll`: with the Windows Camera app showing EyeX1 (1080p30, frames
  served) no process in the user's session had it mapped (WhatsApp running in the tray didn't either). So
  stopping Frame Server is enough to free it, and the MF files need no move-aside.
- App: Start/Stop already drove both (`VirtualCamOutputs.close`), now covered by a test; the camera card names
  WhatsApp and the Camera app when the Windows camera is installed. PyInstaller needs nothing new (ctypes only).

## Phase 4: one camera, real call

- Per Phase 0.2: on Windows 11 either drop the DirectShow filter or give the two distinct roles, so apps
  list exactly one EyeX1; Windows 10 keeps the DirectShow camera.
- **Done when:** a real WhatsApp video call shows EyeX1, and Zoom, Meet/Chrome, Teams, Discord and OBS
  still do. Update README (camera section) and ROADMAP with the results.

### Phase 4 progress (2026-12-03)

- `fa4f1ba`: on Windows 11 `install_vcam.ps1` installs only the Windows camera and removes the DirectShow one
  (`-DirectShow` keeps both); the app sends to whichever are installed. After it, DirectShow apps list one
  camera, "EyeX1 (Windows Virtual Camera)", and the DirectShow CLSID is gone.
- **Blocker: the Windows camera serves one app at a time.** With one client on it (the Camera app, or an
  ffmpeg dshow capture getting 30 fps), a second ffmpeg capture gets 0 frames ("I/O error"), not even the
  "No video" frame, so its stream never starts. The real webcam serves two ffmpeg captures at once (both
  30 fps), and the DirectShow camera allowed several readers. So OBS plus a call would break.
  - Not the shared buffer: a second source instance reuses the existing mapping.
  - Not the missing descriptor attributes: copying `MF_DEVICESTREAM_FRAMESERVER_SHARED` (and the other
    stream attributes) onto the stream descriptor changed nothing (tried, reverted).
  - **A Windows limit, not ours:** Phone Link's "Galaxy S25 Ultra (Windows Virtual Camera)", Microsoft's own
    virtual camera, behaves the same: the first ffmpeg capture got 30 fps for 15 s, a second one 0 frames.
    (Tested through DirectShow clients; two Media Foundation clients at once were not tried.)
- Decision (user, 2026-12-03): **both cameras by default on Windows 11** (`3ca1751`), so several apps can use
  EyeX1 at once; DirectShow apps list it twice. `-WindowsCameraOnly` installs the Windows camera alone.
- With both installed: the Camera app on the Windows camera (30.0 fps) and two ffmpeg captures on DirectShow
  "EyeX1" ran at the same time.
- Checked by the user after restarting each app: OBS, Discord and Edge/Brave on "EyeX1", WhatsApp on "EyeX1
  (Windows Virtual Camera)" all show live video, and a real WhatsApp video call to the phone showed EyeX1 on
  the far end.
- Not covered: native Zoom and Teams (not installed on this PC), Windows 10.
