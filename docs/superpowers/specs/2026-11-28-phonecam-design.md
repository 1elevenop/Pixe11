# PhoneCam: Redmi Note 8 Pro as a wireless PC webcam

## Context
You want to use your Redmi Note 8 Pro as a webcam for streams (OBS) and video calls, over Wi‑Fi, with DroidCam's features and with image quality as the top priority. You'll do this before rooting the phone, so it must work without root. You chose "phone app + PC app". PhoneBox (modifying ersinkoc/phonebox) is a separate project. I'll pick it up after this one, once you say what you want changed.

What's on the PC: Android Studio (its bundled JDK, plus the SDK, NDK and adb), Python 3.14, ffmpeg, OBS Studio (its virtual camera driver comes with it), Git, Node, VS Build Tools 2022. There's no .NET SDK. The project folder holds only the rooting guide, so this is a new build.

## Approach (chosen)
- **Phone:** a native Kotlin app. It uses Camera2 for the image, the phone's hardware video encoder for H.264 (HEVC optional), and sends video plus microphone audio over Wi‑Fi.
- **PC:** a Python desktop app. It finds the phone, decodes the video, shows a preview with camera controls, and feeds the frames into **OBS's virtual camera driver**. Zoom, Meet, Discord and OBS then see a camera named "OBS Virtual Camera", and OBS doesn't have to be open. Phone mic audio goes to **VB‑Cable**, a free virtual microphone.
- Rejected: going straight into OBS over SRT (OBS would have to run during calls, there'd be more delay and no controls on the PC). A browser page on the phone (image quality too low, too little camera control).

## Layout
```
phonecam/
  android/   Kotlin app (Gradle, minSdk 28, targetSdk 34)
  pc/        Python app (uv project, Python 3.12 if 3.14 wheels are missing)
  protocol.md
```
Set up as its own git repo inside the working folder.

## Wire protocol (phone = server, PC = client, one TCP connection)
- Frame header: `type:u8 | len:u32 | payload`. Types:
  - `HELLO`: capability JSON (cameras, sizes, frame rates, zoom range, ISO and shutter ranges, torch/OIS flags)
  - `VIDEO`: one H.264/HEVC frame in Annex‑B form, plus timestamp and keyframe flag
  - `AUDIO`: PCM, 48 kHz, 16‑bit, mono, in 10 ms chunks (no extra compression delay; about 0.8 Mbit/s)
  - `CONTROL`: JSON sent from PC to phone
  - `STATUS`: battery, temperature, fps, bitrate
- Pairing: the phone shows a 4‑digit code and the PC sends it in its first message. This stops other devices on your Wi‑Fi from connecting.
- Discovery: the phone advertises `_phonecam._tcp` on the local network (Android NsdManager, read by `zeroconf` on the PC). You can also type the IP:port by hand. Default port 4747.
- Keeping delay low: if Wi‑Fi can't keep up and the send queue backs up, the phone drops frames until the next keyframe and requests a fresh one. Delay stays low and the image doesn't smear.

## Phone app (android/)
- `CameraController`: Camera2 session that sends the encoder's input surface and the on‑screen preview. Lists every camera Camera2 exposes (rear main, ultrawide, front, plus others if the phone exposes them).
- `VideoEncoder`: MediaCodec feeding from a surface. Resolutions 720p, 1080p and 4K, at 30 or 60 fps where the phone supports it. Bitrate 4 to 50 Mbit/s (default 16 Mbit/s at 1080p). Keyframe every 2 s, plus on request. High profile.
- `AudioCapture`: AudioRecord at 48 kHz, with noise suppression and echo cancel always on (no toggle).
- `StreamServer`: TCP server, pairing code check, framing, frame dropping when behind.
- `StreamService`: foreground service (camera and microphone types) so streaming keeps going with the screen off or dimmed. That saves battery and reduces heat.
- UI: Start, Stop and "dim screen" buttons, the preview, and the IP and pairing code. There are no settings or camera controls on the phone.
- Runtime controls, all made from the PC app: switch camera, zoom, torch, tap to focus and expose, lock or unlock autofocus and exposure, exposure brightness, white balance presets or manual Kelvin, manual ISO and shutter, manual focus distance, stabilization on or off, resolution, fps, bitrate, codec, mic on or off.

## PC app (pc/)
Libraries: PySide6 (window), PyAV (decoding, with hardware decoding via d3d11va when available), pyvirtualcam (OBS backend, NV12 to avoid a color conversion), sounddevice (sends audio to "CABLE Input"), zeroconf, numpy.
- `net.py`: connect, pairing, frame parser, reconnect after drops.
- `decoder.py`: decoder thread. Turns compressed frames into NV12 picture frames.
- `vcam.py`: sends frames to the virtual camera at the stream's fps. Mirror, flip and rotate 90/180 are applied here, done on the PC.
- `audio.py`: small jitter buffer, then out to the VB‑Cable device.
- `ui.py`: phone list or manual IP, connect button, live preview, all the camera controls listed above, a stats bar (fps, bitrate, delay, phone battery and temperature).
- Later, packaged with PyInstaller into one `.exe`.

## Things you'll need to do (I can't do these for you)
- Install **VB‑Cable** (a driver) if you want the phone mic.
- Turn on USB debugging on the phone once so I can install the app over adb.
- Approve downloads when asked: the Gradle wrapper and its dependencies, and the Python packages.

## Build order
1. Video first: phone streams 1080p30 H.264. The PC previews it and feeds the virtual camera, which you can check in the Windows Camera app.
2. HELLO capabilities and all camera controls, both ways.
3. Microphone audio to VB‑Cable.
4. Discovery, pairing code, reconnect, foreground service, screen dimming, status bar.
5. 1080p60, 4K30 and HEVC tuning. Packaging.

## Verification
- Unit tests: frame encode/decode in both Kotlin (JVM test) and Python (pytest), including partial reads and bad pairing codes.
- Testing the PC app without the phone: a Python "fake phone" server streams an H.264 clip made with ffmpeg. That checks decoding, virtual camera output, reconnects and control messages.
- On the real phone: the Windows Camera app and a Meet test call show "OBS Virtual Camera" with the phone image. In OBS, add a Video Capture Device for the virtual camera and an Audio Input for "CABLE Output". Measure delay by filming a stopwatch on the PC screen (target under 150 ms at 1080p60). Check 4K30 holds its frame rate at 30 to 40 Mbit/s on your Wi‑Fi. Check controls (zoom, torch, focus) respond.

## After approval
I'll save this design to `phonecam/docs/superpowers/specs/2026-11-28-phonecam-design.md` and write the step‑by‑step build plan. Then I'll start with step 1 of the build order.
