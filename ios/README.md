# Pixe11 for iPhone

The iPhone app, in development. Step 1 sends the back camera at 1080p30 over Wi-Fi. The design and the next
steps are in `docs/superpowers/specs/2026-12-22-ios-app-design.md`.

It needs iOS 17 or later, and a Mac with Xcode 16 or later to install it. The simulator has no camera.

## Run it on your iPhone

1. In Xcode, sign in with your Apple account: Xcode > Settings > Accounts. A free account is enough.
2. In `ios/Config`, copy `Signing.example.xcconfig` to `Signing.xcconfig` and put in your team id.
   Git ignores this file.
3. Open `ios/Pixe11.xcodeproj`. Connect the iPhone by cable and choose it at the top of the window.
4. On the iPhone, turn on Settings > Privacy & Security > Developer Mode. The iPhone restarts.
   The switch appears only after Xcode has seen the iPhone.
5. Press Run. If iOS says "Untrusted Developer", go to Settings > General > VPN & Device Management,
   tap your account and trust it. Then open the app.
6. Press Start. Allow the camera and the local network. Type the 4-digit code on the PC.

With a free account the app stops opening after 7 days. Press Run in Xcode again; the pairing code stays.

If Xcode says the bundle id is not available, another account already uses it. Add a line to your
`Signing.xcconfig`, for example `PRODUCT_BUNDLE_IDENTIFIER = com.yourname.pixe11`.

Keep the app open while you stream. iOS stops the camera when the app is not on the screen. When you come back,
the PC connects again by itself.

## Code

- `PhoneCamKit/`: the rules (protocol, pairing, send queue, server). No Apple frameworks, so its tests also run on
  Linux, as they do on GitHub: `swift test --package-path ios/PhoneCamKit`, from the repo root.
- `Pixe11/`: the app: camera, encoder, network, screen. It needs Xcode. GitHub builds it on every change
  (`.github/workflows/ci-ios.yml`).
- `tools/simulator_test.sh`: GitHub runs it after each build. The app sends a test picture from the iPhone simulator,
  and the PC app's own client pairs with it and decodes the video. It also checks a wrong code, a refused size, and
  going to the background and back. Screenshots, the first decoded frame and the app's log are kept with the run.
  A real camera, the rotation sensor, permission prompts, heat and Wi-Fi delay still need an iPhone.
- `Config/Version.xcconfig` is a copy of the root `VERSION` file. A test fails when they differ.
