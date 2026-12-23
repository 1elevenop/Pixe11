<div align="center">

<img src="docs/media-kit/social/social-preview@2x.jpg" alt="Pixe11: your Android phone as a Windows webcam and mic, over Wi-Fi" width="100%">

<sub>PHONE &rarr; PC CAMERA &nbsp;&middot;&nbsp; H.264 / HEVC up to 4K &nbsp;&middot;&nbsp; film looks &amp; LUTs &nbsp;&middot;&nbsp; works in Zoom, Meet, Teams, Discord, OBS and WhatsApp</sub>

[![MIT licence](https://img.shields.io/badge/licence-MIT-2057d4?style=flat-square)](LICENSE)
![Android 9+](https://img.shields.io/badge/Android-9%2B-17191d?style=flat-square&logo=android)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-17191d?style=flat-square&logo=windows)

</div>

![Pixe11 on the PC: a picture running through the Kodak Portra 400 look](docs/screenshots/live.png)

<table>
<tr>
<td width="50%"><img src="docs/screenshots/phone-midnight.png" alt="The Pixe11 phone app, Midnight"></td>
<td width="50%"><img src="docs/screenshots/phone-light.png" alt="The Pixe11 phone app, Light"></td>
</tr>
<tr>
<td align="center"><sub>The phone app, Midnight</sub></td>
<td align="center"><sub>&hellip; and Light (it follows the phone's dark mode)</sub></td>
</tr>
</table>

Pixe11 streams the phone camera and microphone to your PC. The PC app adds colour grading and film looks,
then shows the result as a normal camera called **Pixe11**, so any video app can use it.

## Features

| | |
|---|---|
| **Phone camera, properly** | Up to 4K30 or 1080p60 in H.264 or HEVC, every lens (including hidden ones like a periscope), zoom, exposure, white balance, ISO, shutter, focus (with focus peaking on the preview), torch and stabilisation from the PC. |
| **Phone mic too** | The phone microphone arrives in your call app through VB-Cable. |
| **Any source** | A PC webcam, a picture, a GIF or a video can be the camera instead of the phone. |
| **Looks and grading** | 11 film looks and 3D LUTs (`.cube`). A short Simple set of sliders (Brightness, Contrast, Warmth, Colour, Sharpen, Vignette, Zoom), with every other one behind Advanced. Presets you can export, and they can carry your overlays. Changes ease in. |
| **Effects** | ASCII, thermal heat, a fisheye lens, and AI depth: depth view, depth fog and background blur. |
| **Overlays** | Logos, frames, GIFs and videos on top of the picture. Drag them on the preview; set size, rotation and opacity, a green or blue screen key, playback speed, and whether the look applies to them. |
| **Noise removal** | Card 02 → Voice takes fan and keyboard noise out of the phone mic, for calls and recordings. It runs on this PC, with or without an NVIDIA card. |
| **Photo and record** | F9 and F10 save a PNG or an MP4 of exactly what the camera sends, with the phone mic. |
| **Framing** | Mirror, flip, rotate, zoom and pan, and aspect bars. |
| **Fast** | NV12 end to end, colour baked into one table, GPU effects with a CPU fallback. |
| **Wi-Fi or USB cable** | Phones on the network are found by mDNS; a phone on a USB cable is listed with "USB" and needs no Wi-Fi (USB tethering, or adb). A 4-digit pairing code either way. |
| **One-click updates** | Both apps say when a new release is out and update themselves: the PC swaps its program files (your own files stay) and restarts, the phone hands the checked APK to Android's installer. |
| **One design** | Midnight and Light themes, cobalt accent and Geist type on both PC and phone. |

<p align="center">
  <img src="docs/screenshots/effects.png" alt="Card 06 Effects in its Simple view: seven sliders with a one-line hint each" width="300">
  &nbsp;
  <img src="docs/screenshots/usb.png" alt="Card 01 Source: a Redmi on the USB cable listed as (USB) above a Galaxy on Wi-Fi, and a hint to allow USB debugging on another phone" width="300">
</p>
<p align="center"><img src="docs/screenshots/update.png" alt="The update bar: Pixe11 0.6.0 is out, with What's new, Update now and Skip this version" width="720"></p>

## How it works

```
Android phone (Camera2 + MediaCodec)
   |  H.264/HEVC video + mic, TCP 4747, 4-digit pairing code
   v
Pixe11 PC app (decode -> transform -> colour -> effects)
   |-> "Pixe11" virtual camera (DirectShow, and a Windows 11 camera)
   '-> VB-Cable  ->  microphone for your call app
```

## Download

Get both apps from the [latest release](https://github.com/1elevenop/Pixe11/releases/latest):

- **Windows:** [Pixe11-windows-x64.zip](https://github.com/1elevenop/Pixe11/releases/latest/download/Pixe11-windows-x64.zip).
  Unblock the zip (right-click > Properties > Unblock), extract it, double-click **Install cameras.cmd** once,
  then run **Pixe11.exe**. No Visual Studio or Python needed. `README.txt` in the zip has the details.
- **Android:** [Pixe11-android.apk](https://github.com/1elevenop/Pixe11/releases/latest/download/Pixe11-android.apk).
  Open it on the phone to install (Android 9 or newer). It installs over an earlier Pixe11 release build and
  keeps the pairing code and settings.

Building from source instead is described below.

## Quick start

1. Install the Pixe11 camera driver once (in the release zip: **Install cameras.cmd**; from source: [below](#install-the-pixe11-camera-once)) and, for the phone mic, [VB-Cable](https://vb-audio.com/Cable/).
2. Install the phone app ([download](#download) or [build it](#install-the-phone-app)), open it and press **Start**. Note the 4-digit code.
3. Run the PC app, pick the phone under "Phones found", type the code and press **Connect**.
4. In your video app, choose the camera **Pixe11** and the microphone **CABLE Output**.

## Media kit

Logos, app icons, the colour and type sheets, screenshots and the social preview are in
[`docs/media-kit`](docs/media-kit/README.md). They are rebuilt from the app's own logo and design tokens by
`pc/tools/make_media_kit.py`.

## Repository layout

- `android/` - Kotlin phone app (Camera2, MediaCodec, foreground service). No third-party libraries.
- `pc/` - Python/PySide6 Windows app (sources, decode, preview, LUT, looks, virtual camera, audio out).
- `pc/native/pixe11-cam/` and `pc/native/pixe11-mfcam/` - the virtual camera drivers (built from softcam and VCamSample, both MIT).
- `art/logo/` - the One Pixel logo (source of every icon). `art/mascot/` - the bunny, the app's mascot.
- `docs/media-kit/` - press and brand assets. `docs/screenshots/` - the screenshots above.
- `protocol.md` - the phone-to-PC wire protocol. `docs/superpowers/` - design specs and plans.

The project was called PhoneCam, then EyeX1. Code identifiers, the settings store and the wire protocol keep
PhoneCam on purpose. Installing the cameras again moves an old `C:\Program Files\EyeX1` install to
`C:\Program Files\Pixe11`; apps keep Pixe11 as their camera.

Want to help? Read [CONTRIBUTING.md](CONTRIBUTING.md). Found a security problem? See [SECURITY.md](SECURITY.md).

## Requirements

- Phone: Android 9 or newer (minSdk 28). No root.
- PC: Windows 10/11 x64, on the same Wi-Fi/LAN as the phone, or the phone on a USB cable (see [USB cable](#usb-cable)).
- The Pixe11 camera driver, installed once (below).
- [VB-Cable](https://vb-audio.com/Cable/) (VB-Audio Virtual Cable), for the phone microphone. Pixe11 plays into "CABLE Input"; apps record from "CABLE Output". Without it video still works and the app reports that VB-Cable is missing.

## Install the Pixe11 camera (once)

With the [release zip](#download), double-click **Install cameras.cmd** (it runs `tools\install_vcam.ps1`).
From source, it needs Visual Studio 2022 Build Tools with C++ (and a Windows 11 SDK on Windows 11). In
PowerShell from the project folder:

```
powershell -ExecutionPolicy Bypass -File pc\tools\build_vcam.ps1
powershell -ExecutionPolicy Bypass -File pc\tools\install_vcam.ps1
```

The second asks for admin rights once (UAC) and installs two cameras into `C:\Program Files\Pixe11` (an install from before the rename, in `C:\Program Files\EyeX1`, is moved over):

- a DirectShow camera, "Pixe11": Zoom, Meet/Chrome, Teams, Discord and OBS list it, and several of them can
  use it at once;
- on Windows 11, a Windows (Media Foundation) camera for WhatsApp and the Windows Camera app. It is listed as
  "Pixe11 (Windows Virtual Camera)" ("Pixe11" in the Camera app), in the other apps too.

So on Windows 11 most apps list Pixe11 twice: pick "Pixe11", and "Pixe11 (Windows Virtual Camera)" only where
that is the one offered (WhatsApp). Windows lets only one app at a time use a virtual camera (Phone Link's
too), which is why the DirectShow camera stays. `install_vcam.ps1 -WindowsCameraOnly` installs the Windows
camera alone: one Pixe11 everywhere, one app at a time. `install_vcam.ps1 -Uninstall` removes both. Installing or removing restarts the Windows camera service,
which briefly interrupts any camera in use (a webcam in a call too). Restart the Pixe11 app afterwards, and
fully quit WhatsApp (it keeps running in the tray) so it lists the new camera. Start/Stop virtual camera in
the app drives both.

## Install the phone app

From `android/`:

```
gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

Open Pixe11 on the phone and grant camera and microphone permission. The phone shows a 4-digit
pairing code and starts listening on port 4747 (it also advertises itself over mDNS as `_phonecam._tcp`).
"Dim screen" blacks out the display while streaming continues.

## Run the PC app

Packaged build (from `pc/`: `uv run python -m PyInstaller --noconfirm phonecam.spec`): run `pc\dist\Pixe11\Pixe11.exe`.
It is a one-folder build, so keep the whole `dist\Pixe11` folder together. `dist/` and `build/` are git-ignored.

Desktop and Start-menu shortcuts: after building, run
`powershell -ExecutionPolicy Bypass -File pc\tools\make_shortcut.ps1`. It creates (or updates) "Pixe11"
shortcuts pointing at `pc\dist\Pixe11\Pixe11.exe` (and removes old "PhoneCam" ones); run it again if you
move the project folder.

From source (Python 3.14, [uv](https://docs.astral.sh/uv/)), in `pc/`:

```
uv sync
uv run python -m phonecam
```

Optional arguments: `--connect HOST[:PORT] --code 1234` to connect to the phone on start, `--settings FILE.ini`,
`--log FILE` (the windowed exe logs to `%LOCALAPPDATA%\Pixe11\pixe11.log` when it has no console).

## Sources

The "Source" card picks what the camera shows; one runs at a time, and the choice is remembered.

- **Phone** - the phone stream (see Pair and connect). The only source with a microphone and the
  phone's camera controls.
- **Webcam** - a camera on this PC (Pixe11 itself and OBS's virtual camera are never offered). It goes
  through the same output settings and LUT, so a plain webcam gets the grading too. 1080p30 is
  tried first, then 720p30, then the camera's default.
- **Media** - a picture (PNG, JPEG, BMP, WebP), a GIF or a video file shown as the camera, scaled to fit
  1920x1080. A GIF or video plays on a loop at its own speed, without sound. Good for "be right back"
  cards or when no phone is connected.

Start / Stop (Connect / Disconnect for the phone) run the chosen source.

## Virtual camera on/off

"Stop virtual camera" closes the Pixe11 camera (apps see it go away) while the preview keeps running;
"Start virtual camera" brings it back. Remembered between runs.

## Pair and connect

1. Start streaming on the phone and note the 4-digit code.
2. In Pixe11 choose Source "Phone", pick the phone under "Phones found", or type its address (`host` or `host:port`).
3. Enter the 4-digit code and press Connect. A wrong code shows "Wrong code - check the code shown on the phone". The code is remembered for next time. After 100 wrong codes the phone shows a new code. The phone screen counts failed attempts.

   After too many wrong codes the PC says "Too many wrong codes" with the wait:
   - **One device:** after 5 wrong codes the phone refuses that device for a while. Each further 5 doubles the wait, up to 1 h. This lock is for that device only.
   - **All devices together:** they get 60 wrong codes, then 1 more every 12 minutes. The last 5 are kept for devices that gave fewer than 2 wrong codes since you pressed Start. A PC that has paired since then does not wait for this limit.
   - **How long:** the longest single wait is 72 minutes. Another device can use a returned try first; then your PC waits longer.
   - **Stop and Start on the phone** end the lock of your PC and open the last 5 tries to it again. They give no tries back. If a try is left, your PC can pair at once. If none is left, the next one comes 12 minutes after Start.

### USB cable

No Wi-Fi needed, and nothing goes over the network.
There are two ways. In both, press Start on the phone, pick it in card 01, type the code, Connect.

**USB tethering** (simple, no developer mode)
1. Plug the phone into the PC.
2. On the phone: tap **Turn on USB tethering** in Pixe11 and switch it on (or Settings › Hotspot & tethering; Samsung:
   Connections › Mobile Hotspot and Tethering). Android turns it off at every unplug, and no app may turn it on for you.
   To skip this step, use USB debugging.
3. Pixe11 lists it as "Phone (USB tethering)".

With tethering on, Windows may send the PC's internet through the phone, which can use mobile data. Card 01 warns
when that happens. **Keep internet on Wi-Fi** makes Windows use the phone's connection last, and not at all
for IPv6 (one permission prompt); the video stays on the cable. Some mobile plans don't allow tethering: use USB debugging then.

**USB debugging** (adb)
1. On the phone, turn on USB debugging once: Settings › About phone › tap Build number 7 times, then
   Settings › Developer options › USB debugging.
2. Plug it into the PC. The first time, the phone asks "Allow USB debugging?": tap Allow.
3. Press Start on the phone. Pixe11 lists it as "<phone> (USB)"; pick it, type the code, Connect.

Pixe11 uses Google's adb tool for USB debugging and finds it in the Android SDK or on PATH. Without it, **USB cable…** in
card 01 offers to download it from Google (about 7 MB, kept in `%LOCALAPPDATA%\Pixe11\platform-tools`).
Measured on a Redmi Note 8 Pro: 1080p30 over the cable at 29.6 fps, with the phone charging.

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
`%LOCALAPPDATA%\Pixe11\presets`, one file each.

## OBS

Add **Video Capture Device** and choose **Pixe11**, and **Audio Input Capture** with **CABLE Output**.
(OBS hides its own "OBS Virtual Camera" from that list, which is one reason Pixe11 has its own camera.)

## Zoom, Meet, Teams

- Camera: **Pixe11**
- Microphone: **CABLE Output** (Pixe11 plays the phone mic into "CABLE Input")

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
- Delay test: put a millisecond stopwatch on the PC monitor, point the phone camera at it, view the Pixe11 output (the preview or the virtual camera in OBS) beside the real stopwatch, and screenshot both. The difference between the two readings is the delay. Repeat a few times at 1080p60 and take the typical value.
- `probe_phone.py` timing is jitter and queue growth, not glass-to-glass latency (phone and PC clocks are unrelated).

Already measured: 1080p30 H.264 over Wi-Fi gave about 29.4 fps at 15.7 Mbit/s with the phone screen off, over 60 s; with the final build, 30.0 fps at 16.1 Mbit/s, hw decode, audio 100 packets/s with 0 pts regressions.

Limitation: the back camera's auto-exposure range tops out at 30 fps, so 1080p60 is not offered on the
back camera. 60 fps only appears for a camera that supports it; the frame-rate list in the controls
reflects what the selected camera and codec can do.

## Troubleshooting

- **Phone not listed / cannot connect:** the PC connects *out* to the phone on TCP port 4747, so it needs no inbound TCP rule. The phone list (mDNS discovery) needs inbound UDP 5353 on the PC. When Windows asks, allow Pixe11 (or Python, when run from source) on private networks. Typing the phone's IP manually works without that rule. Phone and PC must be on the same subnet. Some routers block client-to-client traffic ("AP isolation"); in that case use a [USB cable](#usb-cable).
- **MIUI / Xiaomi / Redmi phones:** the system may kill the stream when the screen is off. Set Pixe11's battery saver to "No restrictions", enable Autostart, lock the app in the recents screen, and allow the foreground notification. Use the in-app "Dim screen" rather than turning the display off if the stream still stops.
- **Image is sideways or upside down:** the phone streams in sensor orientation. Use the Rotate (0/90/180/270), Mirror and Flip controls on the PC.
- **No audio in Zoom/Meet:** install VB-Cable, and select "CABLE Output" as the microphone. The mic switch in the controls must be on.
- **Pixe11 camera missing:** run `pc\tools\install_vcam.ps1` (see Install the Pixe11 camera), then restart the app that should see it. "Pixe11 camera is in use by another program" means a second Pixe11 app is already sending to it.
- **Choppy or growing delay at high settings:** lower bitrate or frame rate; 2160p needs a strong 5 GHz link. Watch the fps/Mbit/s readout and phone temperature/battery in the stats bar.
- **Privacy:** the phone-to-PC stream is not encrypted. Use Pixe11 on a network you trust, or over a [USB cable](#usb-cable). See `SECURITY.md`.
- **USB phone not listed:** check USB debugging is on, unlock the phone and tap Allow on "Allow USB debugging?". Card 01 says which step is missing. Some cables only charge: try another. A phone set to "Charging only" may need "File transfer" mode on some brands.
- **Packaged exe problems:** read `%LOCALAPPDATA%\Pixe11\pixe11.log`.

## License

Pixe11 is released under the MIT License (`LICENSE`). Third-party components and their licences are listed in
`THIRD-PARTY-NOTICES.md`; the packaged PC app includes GPL-2.0-or-later codec libraries through PyAV, so that
folder as a whole is distributed under the GPL (details there).
