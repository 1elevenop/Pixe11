# Pixe11 for iPhone

The iPhone app, in development. It sends the camera and the microphone to the PC over Wi-Fi. It has run only in
Apple's simulator so far, not on a real iPhone. The design and the next steps are in `docs/superpowers/specs/2026-12-22-ios-app-design.md`.

It needs iOS 17 or later, and a Mac with Xcode 16 or later to install it. The simulator has no camera.

| Works in the simulator | Written, but needs a real iPhone to prove |
|---|---|
| Finding the phone, pairing, a wrong code | Every real lens, its label and its rotation |
| 720p, 1080p, 4K and HEVC video (4K and HEVC below full speed: the Mac encodes in software), two test lenses | 60 fps, and how hot the iPhone gets |
| Sound (a test tone), mute, sound without a picture | The real microphone, and permission questions |
| Every PC control reaches the camera code | What each control does to the picture |
| Closing in the background and coming back | A phone call during a stream |

## Run it on your iPhone

1. In Xcode, sign in with your Apple account: Xcode > Settings > Accounts. A free account is enough.
2. In `ios/Config`, copy `Signing.example.xcconfig` to `Signing.xcconfig` and put in your team id.
   Git ignores this file.
3. Open `ios/Pixe11.xcodeproj`. Connect the iPhone by cable and choose it at the top of the window.
4. On the iPhone, turn on Settings > Privacy & Security > Developer Mode. The iPhone restarts.
   The switch appears only after Xcode has seen the iPhone.
5. Press Run. If iOS says "Untrusted Developer", go to Settings > General > VPN & Device Management,
   tap your account and trust it. Then open the app.
6. Press Start. Allow the camera and the local network. The microphone is off until you switch it on. Type the 4-digit code on the PC.

With a free account the app stops opening after 7 days. Press Run in Xcode again; the pairing code stays.

If Xcode says the bundle id is not available, another account already uses it. Add a line to your
`Signing.xcconfig`, for example `PRODUCT_BUNDLE_IDENTIFIER = com.yourname.pixe11`.

Keep the app open while you stream. iOS stops the camera when the app is not on the screen. When you come back,
the PC connects again by itself.

## Checks that need an iPhone

1. The PC lists the iPhone and pairs. A wrong code is refused.
2. 1080p30 for 10 minutes: at least 29 fps, upright in all four holds.
3. Another app, then back: the PC connects again by itself. Stop closes the connection.
4. Camera, microphone and local network refused: each gives a message with a button to Settings.
5. Each lens has the right label, is upright, and switches without a disconnect.
6. Each PC control changes the picture or is greyed out. ISO alone and shutter alone both work.
7. Microphone: muted from the PC, switched off (the orange dot goes out). Sound and picture match.
8. 4K at 30, 1080p at 60 and 4K at 60 (HEVC), 10 minutes each: the real fps, and whether the PC shows "hot".
9. A phone call during a stream: a message, then picture and sound come back.
10. Dim: the screen goes black, the stream goes on, and a tap brings the old brightness back.
11. The delay next to the Android app on the same Wi-Fi.

## Code

- `PhoneCamKit/`: the rules (protocol, pairing, send queue, server). No Apple frameworks, so its tests also run on
  Linux, as they do on GitHub: `swift test --package-path ios/PhoneCamKit`, from the repo root.
- `Pixe11/`: the app: camera, encoder, network, screen. It needs Xcode. GitHub builds it on every change
  (`.github/workflows/ci-ios.yml`).
- `tools/simulator_test.sh`: GitHub runs it after each build. The app sends a test picture from the iPhone simulator,
  and the PC app's own client pairs with it and decodes the video. It also checks a wrong code, a refused size, and
  going to the background and back, each size, the microphone, the lens switch and every control. Screenshots, the first decoded frame and the app's log are kept with the run.
  A real camera, the rotation sensor, permission prompts, heat and Wi-Fi delay still need an iPhone.
- `Config/Version.xcconfig` is a copy of the root `VERSION` file. A test fails when they differ.
