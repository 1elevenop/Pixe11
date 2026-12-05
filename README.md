# EyeX1

<img src="pc/phonecam/assets/eyex1-icon.png" alt="EyeX1" width="128">

Turn an Android phone (or a PC webcam, or a still image) into a Windows virtual camera named
**EyeX1**, with rotation, mirroring and 3D LUT colour grading. The phone app streams camera (H.264 or
HEVC) and mic audio over Wi-Fi to the PC app, which feeds the **EyeX1** camera (video) and
**VB-Cable** (audio), so Zoom, Meet, Teams, OBS and the like see an ordinary camera and microphone.

- `android/` - Kotlin phone app (Camera2, MediaCodec, foreground service).
- `pc/` - Python/PySide6 Windows app (sources, decode, preview, LUT, virtual camera, audio out).
- `pc/native/eyex1-cam/` - the EyeX1 virtual camera driver (built from softcam, MIT).
- `art/mascot/` - the EyeX1 bunny logo (source of every icon); `branding/` holds the old pre-mascot logo, unused. `protocol.md` - wire protocol. `docs/superpowers/` - specs and plans.

(The project was called PhoneCam before; code identifiers, the settings store and the wire protocol
keep that name.)

## Requirements

- Phone: Android 9 or newer (minSdk 28). No root.
- PC: Windows 10/11 x64, on the same Wi-Fi/LAN as the phone.
- The EyeX1 camera driver, installed once (below).
- [VB-Cable](https://vb-audio.com/Cable/) (VB-Audio Virtual Cable), for the phone microphone. EyeX1 plays into "CABLE Input"; apps record from "CABLE Output". Without it video still works and the app reports that VB-Cable is missing.

## Install the EyeX1 camera (once)

Needs Visual Studio 2022 Build Tools with C++ (and a Windows 11 SDK on Windows 11). In PowerShell from the
project folder:

```
powershell -ExecutionPolicy Bypass -File pc\tools\build_vcam.ps1
powershell -ExecutionPolicy Bypass -File pc\tools\install_vcam.ps1
```

The second asks for admin rights once (UAC) and installs two cameras into `C:\Program Files\EyeX1`:

- a DirectShow camera, "EyeX1": Zoom, Meet/Chrome, Teams, Discord and OBS list it, and several of them can
  use it at once;
- on Windows 11, a Windows (Media Foundation) camera for WhatsApp and the Windows Camera app. It is listed as
  "EyeX1 (Windows Virtual Camera)" ("EyeX1" in the Camera app), in the other apps too.

So on Windows 11 most apps list EyeX1 twice: pick "EyeX1", and "EyeX1 (Windows Virtual Camera)" only where
that is the one offered (WhatsApp). Windows lets only one app at a time use a virtual camera (Phone Link's
too), which is why the DirectShow camera stays. `install_vcam.ps1 -WindowsCameraOnly` installs the Windows
camera alone: one EyeX1 everywhere, one app at a time. `install_vcam.ps1 -Uninstall` removes both. Installing or removing restarts the Windows camera service,
which briefly interrupts any camera in use (a webcam in a call too). Restart the EyeX1 app afterwards, and
fully quit WhatsApp (it keeps running in the tray) so it lists the new camera. Start/Stop virtual camera in
the app drives both.

## Install the phone app

From `android/`:

```
gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

Open EyeX1 on the phone and grant camera and microphone permission. The phone shows a 4-digit
pairing code and starts listening on port 4747 (it also advertises itself over mDNS as `_phonecam._tcp`).
"Dim screen" blacks out the display while streaming continues.

## Run the PC app

Packaged build (from `pc/`: `uv run pyinstaller --noconfirm phonecam.spec`): run `pc\dist\EyeX1\EyeX1.exe`.
It is a one-folder build, so keep the whole `dist\EyeX1` folder together. `dist/` and `build/` are git-ignored.

Desktop and Start-menu shortcuts: after building, run
`powershell -ExecutionPolicy Bypass -File pc\tools\make_shortcut.ps1`. It creates (or updates) "EyeX1"
shortcuts pointing at `pc\dist\EyeX1\EyeX1.exe` (and removes old "PhoneCam" ones); run it again if you
move the project folder.

From source (Python 3.14, [uv](https://docs.astral.sh/uv/)), in `pc/`:

```
uv sync
uv run python -m phonecam
```

Optional arguments: `--connect HOST[:PORT] --code 1234` to connect to the phone on start, `--settings FILE.ini`,
`--log FILE` (the windowed exe logs to `%LOCALAPPDATA%\EyeX1\eyex1.log` when it has no console).

## Sources

The "Source" card picks what the camera shows; one runs at a time, and the choice is remembered.

- **Phone** - the phone stream (see Pair and connect). The only source with a microphone and the
  phone's camera controls.
- **Webcam** - a camera on this PC (EyeX1 itself and OBS's virtual camera are never offered). It goes
  through the same output settings and LUT, so a plain webcam gets the grading too. 1080p30 is
  tried first, then 720p30, then the camera's default.
- **Image** - a still image (PNG, JPEG, BMP, WebP) shown as the camera, scaled to fit 1920x1080, for
  "be right back" cards or when no phone is connected.

Start / Stop (Connect / Disconnect for the phone) run the chosen source.

## Virtual camera on/off

"Stop virtual camera" closes the EyeX1 camera (apps see it go away) while the preview keeps running;
"Start virtual camera" brings it back. Remembered between runs.

## Pair and connect

1. Start streaming on the phone and note the 4-digit code.
2. In EyeX1 choose Source "Phone", pick the phone under "Found on this network", or type its address (`host` or `host:port`).
3. Enter the 4-digit code and press Connect. A wrong code shows "Wrong code - check the code shown on the phone". The code is remembered for next time. After 5 wrong codes the phone refuses pairing for a while, and the PC says "Too many wrong codes" with the wait. Each further 5 doubles the wait, up to 1 h. After 20 wrong codes the phone shows a new code, and the phone screen counts failed attempts.

Over USB instead of Wi-Fi: `adb forward tcp:4747 tcp:4747`, then connect to `127.0.0.1`.

Resolution, frame rate, bitrate, codec, camera, zoom, exposure, white balance, ISO, shutter, focus,
stabilisation and the mic switch are in the controls panel. The output transform (mirror, flip, rotate
0/90/180/270 degrees) is applied on the PC and remembered between runs.

## LUT

The "LUT" panel applies a 3D colour LUT (Adobe/Resolve `.cube`, size 2-65) to the output, after
mirror/flip/rotate, so the virtual camera and the preview both show the graded picture. "Load .cube..."
picks the file, "Strength" blends between the original (0 %) and the full LUT (100 %), "Clear" removes it.
The file and strength are remembered; if the file is missing or invalid at start-up, the LUT is cleared and
the status line says why. 1D LUTs are not supported.

Each LUT is baked once at load (about 0.4 s for a 33^3 LUT) into a YUV lookup table with chroma quantised
to 64 levels, so the source colour is off by at most 1.5 code values in U/V; a strength change only
re-blends (~20 ms). Measured on the development PC: 1080p about 6 ms per frame, 2160p about 22 ms
(`uv run python tools/bench_lut.py`), so 1080p30/60 and 2160p30 hold their frame rate. At 0 % or with no
LUT loaded nothing extra runs.

## Looks

The "Looks" card has 11 built-in film looks, applied after the LUT on every source (phone, webcam,
image): Kodak Gold 200, Kodak Portra 400, Fuji Superia 400, Polaroid Vintage, 90s Disposable Camera,
Y2K Digicam, CineStill 800T, Black & White Film, Instax Pastel, Faded 90s Film and Dreamy Soft Focus.
"Strength" blends from the original (0 %, which switches the look off entirely) to the full look. The
choice and strength are remembered.

Each look has two parts (`pc/phonecam/looks.py`):

- a colour grade (white balance and exposure in linear light with a hue-preserving highlight
  shoulder, a luminance tone curve, matte fade, split toning, per-hue saturation/shift, a channel mix
  for B&W), evaluated exactly into the same NV12 tables as the LUT;
- optical effects a LUT cannot do: animated film grain (strongest in the mid-tones, softer colour
  dye grain), vignette, bloom/soft glow, CineStill-style red halation around highlights, and
  digicam sharpening.

All looks keep skin tones natural (tested), never invert a grey ramp, and cost 14-22 ms per 1080p
frame on the development PC. Picking a look the first time prepares its table in the background
(under 1.2 s); switching back is instant.

`uv run --with pillow python tools/looks_gallery.py OUT_DIR [IMAGE ...]` renders every look on test
images (Windows wallpapers and a colour/skin chart by default) side by side with the original.

## Effect presets

The Effects card has a preset row: the 11 built-in film recipes plus your own. Picking one sets the
sliders (zoom and pan stay as they are); a " •" after the name means the sliders have moved away from
it. **Save as...** stores the current sliders under a name, **Save** updates the chosen preset, and the
menu next to it renames, deletes, exports or imports a preset as a `.json` file. Your presets live in
`%LOCALAPPDATA%\EyeX1\presets`, one file each.

## OBS

Add **Video Capture Device** and choose **EyeX1**, and **Audio Input Capture** with **CABLE Output**.
(OBS hides its own "OBS Virtual Camera" from that list, which is one reason EyeX1 has its own camera.)

## Zoom, Meet, Teams

- Camera: **EyeX1**
- Microphone: **CABLE Output** (EyeX1 plays the phone mic into "CABLE Input")

## Tuning results

Targets from the plan, measured on a Redmi Note 8 Pro over home Wi-Fi (2026-11-28, phone charging,
35-36 °C). The delay test is manual and still **PENDING**. Run from `pc/` with the phone address
and code (`probe_phone.py` asks the phone for the config, measures fps, bitrate and receive jitter, then
restores 1080p30 H.264 16 Mbit/s). Format: `WxH@FPS:KBPS[:h264|hevc]`.

| Check | Target | Result | How to run |
|---|---|---|---|
| 1080p60 at 20 Mbit/s | holds 60 fps (fps within ~5% of target) | Not supported on this phone: both cameras top out at 30 fps (HELLO lists no `@60` size in any codec) | `uv run python tools/probe_phone.py <phone-ip> <code> --seconds 20 --camera <id> --stream 1920x1080@60:20000[:hevc]` (see below) |
| 2160p30 at 35 Mbit/s | holds 30 fps | PASS (HEVC only; back camera): 29.6 fps, 34.7 Mbit/s over 20 s, hw decode, jitter p95 90 ms | `uv run python tools/probe_phone.py <phone-ip> <code> --seconds 20 --stream 3840x2160@30:35000:hevc` |
| HEVC 1080p30 decodes | decodes, stats show frames | PASS: 298/298 frames decoded (hw), 29.7 fps, 15.8 Mbit/s, jitter p95 18 ms | `uv run python tools/probe_phone.py <phone-ip> <code> --seconds 10 --stream 1920x1080@30:16000:hevc --save hevc.png` |
| Delay at 1080p60 (run at 1080p30, since 60 fps is not offered) | under 150 ms | PENDING | Manual, see below |

Reading the probe output: it prints the cameras from HELLO first (`camera id=... facing=... h264: 1920x1080@30; hevc: ...`, each size with its max fps), and at the end the measured VIDEO packets per second (`in 20.0s: N VIDEO packets (X/s)`). That X is the fps; the pass criterion is within about 5% of the requested fps (57 or more for 60, 28.5 or more for 30).

1080p60 check: read the `camera id=` lines and pick a camera whose entry lists `1920x1080@60`; put its id in `--camera`. If only the `hevc` list offers 1080p60 (the phone's AVC encoder can be level 4.1, no 1080p60), add `:hevc` to the stream spec; otherwise leave it as h264. If no camera offers `1920x1080@60` in any codec, the result is "not supported on this phone", not a failure; the probe would otherwise end in "stream request NOT applied ... FAIL". The probe leaves the chosen camera selected afterwards (it only restores the stream config), so switch back with `--camera <id>` if needed.

Notes on the table:

- The phone advertises sizes per codec, so 2160p appears only for a codec whose encoder can do it (HEVC is the usual one); the PC picks a codec that can do the chosen size.
- Delay test: put a millisecond stopwatch on the PC monitor, point the phone camera at it, view the EyeX1 output (the preview or the virtual camera in OBS) beside the real stopwatch, and screenshot both. The difference between the two readings is the delay. Repeat a few times at 1080p60 and take the typical value.
- `probe_phone.py` timing is jitter and queue growth, not glass-to-glass latency (phone and PC clocks are unrelated).

Already measured: 1080p30 H.264 over Wi-Fi gave about 29.4 fps at 15.7 Mbit/s with the phone screen off, over 60 s; with the final build, 30.0 fps at 16.1 Mbit/s, hw decode, audio 100 packets/s with 0 pts regressions.

Limitation: the back camera's auto-exposure range tops out at 30 fps, so 1080p60 is not offered on the
back camera. 60 fps only appears for a camera that supports it; the frame-rate list in the controls
reflects what the selected camera and codec can do.

## Troubleshooting

- **Phone not listed / cannot connect:** the PC connects *out* to the phone on TCP port 4747, so it needs no inbound TCP rule. The phone list (mDNS discovery) needs inbound UDP 5353 on the PC. When Windows asks, allow EyeX1 (or Python, when run from source) on private networks. Typing the phone's IP manually works without that rule. Phone and PC must be on the same subnet. Some routers block client-to-client traffic ("AP isolation"); in that case use `adb forward` over USB.
- **MIUI / Xiaomi / Redmi phones:** the system may kill the stream when the screen is off. Set EyeX1's battery saver to "No restrictions", enable Autostart, lock the app in the recents screen, and allow the foreground notification. Use the in-app "Dim screen" rather than turning the display off if the stream still stops.
- **Image is sideways or upside down:** the phone streams in sensor orientation. Use the Rotate (0/90/180/270), Mirror and Flip controls on the PC.
- **No audio in Zoom/Meet:** install VB-Cable, and select "CABLE Output" as the microphone. The mic switch in the controls must be on.
- **EyeX1 camera missing:** run `pc\tools\install_vcam.ps1` (see Install the EyeX1 camera), then restart the app that should see it. "EyeX1 camera is in use by another program" means a second EyeX1 app is already sending to it.
- **Choppy or growing delay at high settings:** lower bitrate or frame rate; 2160p needs a strong 5 GHz link. Watch the fps/Mbit/s readout and phone temperature/battery in the stats bar.
- **Packaged exe problems:** read `%LOCALAPPDATA%\EyeX1\eyex1.log`.

## License

EyeX1 is released under the MIT License (`LICENSE`). Third-party components and their licences are listed in
`THIRD-PARTY-NOTICES.md`; the packaged PC app includes GPL-2.0-or-later codec libraries through PyAV, so that
folder as a whole is distributed under the GPL (details there).
