# Pixe11 for iPhone (design)

Status: **draft, waiting for the user's approval.** Route (native app) and approach A picked by the user on 2026-12-22.

## Intent

An iPhone owner uses Pixe11 the way an Android owner does: open the app, press Start, type the 4-digit code on the
PC, connect. My reading of the why: people without an Android phone can use Pixe11 too.

The user has a Mac and an iPhone. Claude writes the code in cloud sessions on Linux; the user runs it on the iPhone.

## Goals, non-goals, anti-goals

- **Goals:** same protocol and pairing as Android; 1080p30 over Wi-Fi first; then mic, lenses, camera controls,
  4K and 60 fps; then the USB cable and TestFlight.
- **Not in the first version:** iPad layout, usage history, an in-app updater (Apple does updates), streaming in the
  background (iOS stops the camera), HDR and Dolby Vision, Android's hidden-lens ids.
- **Failure even if it works:** a break for current Android phones or older PC apps; a delay the user can see next to
  the Android app on the same Wi-Fi; a camera or mic that stays on after Stop.

## Approaches

| | Trade-off |
|---|---|
| **A. Plain Swift, Apple frameworks only (picked)** | Protocol and pairing exist a third time (Python, Kotlin, Swift). Full control of lenses and delay, no third-party code, Android untouched. |
| B. Kotlin Multiplatform for the shared rules | Shares about 660 of 4,900 lines, but restructures a working Android app. Camera, video and UI are still separate. |
| C. Swift with a streaming library | Quick first picture, but made for RTMP/SRT. Less control of camera and delay. |

## Structure

```
ios/
  Pixe11.xcodeproj        app target, iOS 17+, iPhone only
  Pixe11/                 SwiftUI screens, camera, encoder, network, Info.plist, assets
  PhoneCamKit/            Swift package, Foundation only: the rules, no Apple camera or UI types
  Signing.xcconfig        gitignored: the user's team id (an example file is committed)
.github/workflows/ci-ios.yml
```

`PhoneCamKit` has no iOS types, so `swift test` runs on Linux in a cloud session and on GitHub's Mac. The app target
can only be compiled on a Mac: by GitHub (simulator, no signing) or by the user.

| PhoneCamKit part | Same rules as (Android) |
|---|---|
| Framing, message types, JSON | `net/Protocol.kt`, checked with `protocol/vectors.json` |
| Send queue: drop video older than 200 ms or over 4 MiB, then wait for a keyframe; dead after 3 s | `net/SendQueue.kt` |
| Wrong codes: lockout every 5th (30 s, doubling to 1 h), new code every 20th | `net/AuthThrottle.kt`, `Pairing.kt` |
| Stream config: merge, validate, fall back | `media/StreamConfig.kt`, `ConfigFallback.kt` |
| Control commands clamped to what the lens can do | `camera/ControlHandler.kt` |
| Camera / Microphone switches: at least one on, mic off at first | `Sending.kt` |
| Length-prefixed video to Annex-B, SPS/PPS (and VPS) before each keyframe | new: Apple's encoder gives another layout |

The Kotlin unit tests for these parts are ported with them.

## How it streams

```
AVCaptureSession -> video frames -> VTCompressionSession -> Annex-B -> SendQueue -> NWConnection -> PC
        └--------> mic samples -> 48 kHz mono, 10 ms chunks -----------^
```

- **Server:** `NWListener` on TCP 4747, no-delay, advertised as `_phonecam._tcp`. One client; a newly paired one replaces
  the old one. At most 4 unpaired connections, 5 s to send AUTH, 1 KiB limit on that message.
- **Encoder:** real time, no frame reordering, keyframe every 2 s and on request. H.264 and HEVC, 4-50 Mbit/s,
  default 1080p30 H.264 at 16 Mbit/s. SDR, BT.709, video range.
- **Work only when needed:** the encoder runs only while a PC is paired; the camera while there is a PC or a preview.
- **Mic:** from the same capture session, so sound and picture share one clock. `mic{on:false}` sends silence;
  the Microphone switch off stops recording.
- **Rotation:** the stream stays the sensor's own image. STATUS `rotation` comes from Apple's
  `AVCaptureDevice.RotationCoordinator`, which also handles iPhones with a differently mounted front sensor. This is why
  the app needs **iOS 17**, not 16 as first proposed.
- **Off screen:** iOS suspends the app. It closes the connection cleanly, and starts the server again when the user comes
  back; the PC reconnects by itself. The screen does not lock while streaming. "Dim" is a black cover with low
  brightness, as on Android.
- **Interrupted camera** (a call, another app): STATUS keeps going and the app shows the reason; video resumes with a
  keyframe.

## Camera controls on iPhone

Each physical lens is one camera in HELLO, with Apple's `uniqueID` as its id and a label such as "Ultrawide 0.5×". The
default back wide lens comes first.

| Command | On iPhone |
|---|---|
| `zoom`, `torch`, `af_lock`, `ae_lock`, `focus_point` | Direct match |
| `exposure_comp` | Exposure bias in 1/3-stop steps, -3 to +3 EV |
| `iso`, `shutter` | Apple sets both together. If only one is manual, the other stays at its last automatic value. Shutter is at most one frame long |
| `wb` | Presets are fixed Kelvin values; manual through `temperatureAndTint` gains |
| `focus_distance` | Apple has a 0-1 lens position, not diopters. Mapped linearly from the lens's nearest focus distance, so the scale is approximate |
| `stabilization` | Apple's standard mode, off by default (it adds delay). HELLO sends `eis`, and `ois` false |

**One protocol note:** iOS does not tell apps the battery temperature. `temp_c` becomes optional in `protocol.md`. The PC
app already shows it only when present. `hot` is sent at Apple's "serious" or "critical" thermal state.

## What the user sees

```
┌──────────────────────────┐
│ Pixe11            ● Live │
│ ┌──────────────────────┐ │
│ │    camera preview    │ │
│ └──────────────────────┘ │
│ 192.168.1.23:4747        │
│ CODE  4 8 2 7            │
│ Send to PC  Camera [on]  │
│             Mic    [off] │
│ [  Stop  ]     [ Dim ]   │
└──────────────────────────┘
```

Midnight and Light follow the iPhone's setting, with the cobalt accent and Geist fonts of the other apps. The screen also shows failed
pairing attempts, "no Wi-Fi", and a button to iOS Settings when camera, mic or local network access was refused.

## Steps

Each step ends with a test on the user's iPhone before the next one starts.

1. **Wi-Fi video.** PhoneCamKit, server, pairing, back camera, 1080p30 H.264, STATUS, preview, CI.
   *Done when:* the PC lists the iPhone, pairs, and shows upright video for 10 minutes at 29 fps or more.
2. **Close to Android.** Mic, all lenses, the controls above, HEVC, 720p / 4K / 60 fps, interruptions, dim, final look.
   *Done when:* every PC control works or is greyed out, and delay is measured next to the Android app.
3. **USB cable and sharing.** On the PC, reach port 4747 through Apple's own USB service (`usbmux`, installed with Apple
   Devices or iTunes), the way adb is used for Android. No Personal Hotspot and no mobile data. If that service proves
   unusable, extend `tether.py` to the iPhone's hotspot adapter. Then TestFlight, a privacy policy, and the App Store.
   *Needs:* the Apple Developer Program (99 USD a year).

Streaming to the PC over Wi-Fi needs no PC release. Step 3's cable part does.

## Constraints

- Free Apple account: a test install stops after 7 days; press Run in Xcode again.
- The simulator has no camera. GitHub can only prove that the app compiles and that its rules pass.
- No third-party Swift packages. App version from the root `VERSION` file, as for Android.
- Android and PC behaviour must not change in steps 1 and 2.

## My calls (please check)

iOS 17 minimum · iPhone only · portrait screen, phone held any way · bundle id `io.github.1elevenop.pixe11` ·
USB through Apple's service instead of Personal Hotspot · the name in the PC list is "iPhone", since iOS hides the
user's device name from apps.

## Left to the builder

Class layout, threading, exact Kelvin per preset, encoder rate limits, accessibility labels, and how the CI is cached.
