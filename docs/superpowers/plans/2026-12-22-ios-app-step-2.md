# iPhone app, step 2 (close to Android) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The iPhone app sends the microphone, offers every lens, HEVC, 720p / 4K / 60 fps, and answers every camera control of the PC app.

**Architecture:** As in step 1, every rule goes in `PhoneCamKit` and is tested on Linux: which config is allowed, what a command changes, how sound is cut into chunks. The app target only turns those results into AVFoundation and VideoToolbox calls. `StreamEngine` stays the one owner of the state, on its serial queue.

**Tech Stack:** Swift 5 language mode, SwiftUI, AVFoundation, VideoToolbox, XCTest, GitHub Actions. No new packages.

**Spec:** `docs/superpowers/specs/2026-12-22-ios-app-design.md`, step 2. Wire format: `protocol.md`.

## A change from the spec: no iPhone for testing

The spec says that each step is tested on the user's iPhone before the next one starts. The user has no Mac and no
iPhone, so this plan starts without that test. Every part falls in one of two groups:

| Proven by tests on Linux and in the simulator | Written, but unproven until somebody runs it on an iPhone |
|---|---|
| Rules for sizes, codecs, fallback, commands, switches | Real lenses, focus, exposure, white balance, torch, stabilization |
| H.264 stream at 720p, 1080p, 4K; HEVC if the simulator has an encoder | 60 fps, heat, delay next to the Android app |
| Sound chunks, mute, Microphone switch (test tone) | The real microphone, permission questions, a phone call |
| Lens switch between two test pictures, commands reach the camera | The picture of each real lens is upright |

`ROADMAP.md` step 2 stays ❌ until the right column is checked. Tasks 1 to 5 are mostly in the left column, so a stop
after Task 5 still leaves something useful and tested.

## Global Constraints

- iOS 17 minimum, iPhone only, portrait screen. No third-party Swift packages. `PhoneCamKit` imports Foundation only.
- Nothing under `android/` or `pc/phonecam/` changes. The wire format does not change.
- SDR, BT.709, 8-bit video range. Bitrate 4000 to 50000 kbit/s. Frame rate 30 or 60. Default 1080p30 H.264 at 16000.
- Audio: s16le, mono, 48 kHz, chunks of exactly 960 bytes (10 ms).
- Kelvin 2000 to 10000, 5500 when none is given. Exposure index -9 to +9, step 1/3 EV.
- Camera on and Microphone off at first. At least one stays on.
- A camera or mic must never stay on after Stop, or after its switch goes off.
- `ROADMAP.md` marks change in the same change as the work.

## Review Focus

1. The PC switches to a lens that cannot do the running size (4K60 to the front lens): the stream goes on at the nearest size it can do (Task 1, `testFitToFallsBackInOrder`; Task 2, `testRejectedSwitchKeepsCameraAndSettings`).
2. Mic switched on without permission, or refused: the app says so, `audio` stays false, the video goes on (Task 3, `testNoticePriority`).
3. Sound stops for a moment (a call, another app) and comes back: its time jumps with it and never goes backwards (Task 3, `testChunkerFollowsAGap`).
4. A command with a wrong type, a missing value, or for something the lens lacks: ignored, never a crash (Task 2, `testBadValuesAreIgnored`).
5. A new PC connects after another one left odd settings: it starts on the default lens with default settings and an audible mic (Task 2, `testResetGoesBackToDefaults`; Task 5, Step 4).

## Files

| File under `ios/` | Change |
|---|---|
| `PhoneCamKit/Sources/PhoneCamKit/StreamConfig.swift` | New: `SizeCap`, `StreamConfig` (moved from `Messages.swift`), `fitTo`, `ConfigFallback` |
| `.../CameraRules.swift` | New: `CameraCaps`, `CameraSettings`, `ControlHandler`, value conversions, lens labels |
| `.../Sound.swift` | New: `Sending`, `PcmChunker` |
| `.../Messages.swift`, `ServerCore.swift`, `Notice.swift` | HELLO from `CameraCaps`; `sendAudio`; mic problems |
| `Pixe11/VideoEncoder.swift` | HEVC, `static let codecs` |
| `Pixe11/CameraController.swift` | Lenses, formats, video on/off, mic input |
| `Pixe11/CameraSettings+Device.swift` | New: `CameraSettings` onto an `AVCaptureDevice` |
| `Pixe11/Microphone.swift` | New: sample buffers to 48 kHz mono s16le |
| `Pixe11/StreamEngine.swift`, `StreamModel.swift`, `ContentView.swift`, `SimulatorCamera.swift` | Wiring, switches, Dim, test tone and second test picture |
| `Config/Info.plist` | Microphone text |
| `tools/simulator_test.sh`, `../pc/tools/probe_phone.py` | New checks; the probe gets `--send JSON` |

Linux test run: `swift test --disable-swift-testing --package-path ios/PhoneCamKit`.

---

### Task 1: Sizes, codecs and fallback

**Produces:**
```swift
public struct StreamConfig {                         // moved; merged(_:) and json(camera:) unchanged
    public func problem(sizes: [String: [SizeCap]]) -> String?      // sizes per codec; replaces problem(sizes:codecs:)
    public func fitTo(_ sizes: [String: [SizeCap]]) -> StreamConfig?
}
public struct ConfigFallback {
    public private(set) var lastGood: StreamConfig?
    public init()
    public mutating func succeeded(_ config: StreamConfig)
    public mutating func newEpisode()
    /// The next config to try on a lens with these sizes, or nil to stay stopped.
    public mutating func failed(_ config: StreamConfig, sizes: [String: [SizeCap]]) -> StreamConfig?
}
```

- [ ] **Step 1: Failing tests** in `StreamConfigTests.swift`. Port `ConfigFallbackTest.kt`, all its cases, with the same names. Add:

```swift
let sizes = ["h264": [SizeCap(width: 1920, height: 1080, maxFps: 60), SizeCap(width: 1280, height: 720, maxFps: 60)],
             "hevc": [SizeCap(width: 3840, height: 2160, maxFps: 60), SizeCap(width: 1920, height: 1080, maxFps: 60)]]

func testSizeDependsOnCodec() {
    XCTAssertNotNil(StreamConfig(width: 3840, height: 2160).problem(sizes: sizes))
    XCTAssertNil(StreamConfig(width: 3840, height: 2160, fps: 60, codec: "hevc").problem(sizes: sizes))
    XCTAssertNotNil(StreamConfig(codec: "av1").problem(sizes: sizes))
}
func testFitToFallsBackInOrder() {
    let front = ["hevc": [SizeCap(width: 1920, height: 1080, maxFps: 30)]]
    XCTAssertEqual(StreamConfig(width: 3840, height: 2160, fps: 60, bitrateKbps: 40000, codec: "hevc").fitTo(front),
                   StreamConfig(width: 1920, height: 1080, fps: 30, bitrateKbps: 40000, codec: "hevc"))
    XCTAssertNil(StreamConfig().fitTo(front))        // the codec is kept, so nothing fits
}
```

- [ ] **Step 2:** Run. Expected: fail, `fitTo` not found.
- [ ] **Step 3:** Implement. `fitTo` order, codec and bitrate kept: itself, at 30 fps, 1080p, 1080p30, 720p, 720p30. Fallback order: last good, `StreamConfig().fitTo(sizes)`, then 720p30 H.264 at 6000. Each is tried once per episode.
- [ ] **Step 4:** Change the one caller, `StreamEngine.control`, so it compiles with `["h264": [CameraController.size]]`. Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: rules for sizes, codecs and fallback`.

### Task 2: Lens and control rules

**Consumes:** `StreamConfig`, `fitTo`.
**Produces:**
```swift
public struct CameraCaps {                                    // replaces CameraInfo
    public var id, facing, label: String
    public var sizes: [String: [SizeCap]]                     // per codec
    public var zoom: ClosedRange<Double>                      // 1...1 when fixed
    public var torch, stabilization, manualWb, focusPoint: Bool
    public var iso: ClosedRange<Int>?, shutterNs: ClosedRange<Int64>?, focusMinDiopters: Double?
    public var ev: ClosedRange<Int>
}
public struct CameraSettings: Equatable {
    public var zoom = 1.0, torch = false, afLock = false, aeLock = false
    public var focusPoint: FocusPoint?, focusTap = 0          // FocusPoint: Equatable { x, y }; focusTap goes up at each tap
    public var ev = 0, wb = "auto", kelvin: Int?, iso: Int?, shutterNs: Int64?, focusDiopters: Double?, stabilization = false
}
public final class ControlHandler {
    public private(set) var caps: CameraCaps, settings: CameraSettings
    public init(caps: CameraCaps, lookup: @escaping (String) -> CameraCaps?, config: @escaping () -> StreamConfig,
                onSettings: @escaping (CameraSettings) -> Void, restart: @escaping (StreamConfig, _ cameraId: String) -> Bool)
    public func reset(to caps: CameraCaps)
    public func handle(_ message: [String: Any])              // not `keyframe` and not `mic`
}
public func helloJSON(cameras: [CameraCaps], codecs: [String]) -> [String: Any]
public func lensLabel(facing: String, fieldOfView: Double, wideFieldOfView: Double) -> String
public func lensPosition(diopters: Double, minDiopters: Double) -> Double     // 1 = far, 0 = nearest
public func presetKelvin(_ mode: String) -> Int?
public struct ManualExposure: Equatable { public let iso: Int, shutterNs: Int64 }
/// Nil when both are automatic. A missing value is the last automatic one. Shutter is at most one frame.
public func manualExposure(_ s: CameraSettings, lastIso: Int, lastShutterNs: Int64, fps: Int, caps: CameraCaps) -> ManualExposure?
```

- [ ] **Step 1: Failing tests** in `CameraRulesTests.swift`. Port every case of `ControlHandlerTest.kt` except `shutterAndIsoBothRequiredForManualExposure`: the iPhone rule differs. Add:

```swift
func testManualExposureKeepsTheOtherValue() {
    var s = CameraSettings(); s.iso = 400
    XCTAssertEqual(manualExposure(s, lastIso: 80, lastShutterNs: 8_000_000, fps: 30, caps: back), ManualExposure(iso: 400, shutterNs: 8_000_000))
    s.iso = nil; s.shutterNs = 50_000_000
    XCTAssertEqual(manualExposure(s, lastIso: 80, lastShutterNs: 8_000_000, fps: 60, caps: back), ManualExposure(iso: 80, shutterNs: 16_666_666))
    XCTAssertNil(manualExposure(CameraSettings(), lastIso: 80, lastShutterNs: 8_000_000, fps: 30, caps: back))
}
func testBadValuesAreIgnored()        // zoom "2", iso true, focus_point without y, wb mode "x", {} : settings unchanged, no callback
func testResetGoesBackToDefaults()    // after iso, wb and a lens switch, reset(to: back) gives CameraSettings() and calls onSettings
func testLensLabels()                 // fov 106 with wide 74 -> "Ultrawide 0.6×"; wide -> "Back"; fov 28 -> "Tele 3×"; front -> "Front"
func testLensPosition()               // 0 diopters -> 1; min -> 0; half -> 0.5; above min -> 0
func testHelloMatchesProtocol()       // every key of protocol.md HELLO; a missing range is null; ev [-9, 9], ev_step 1/3; ois false, eis = stabilization
```

- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** Implement. Behaviour is `ControlHandler.kt`'s: clamp to the lens, call back only on a real change, unlock clears the focus point, a rejected lens switch puts lens and settings back. JSON booleans must not pass as numbers. Presets: daylight 5500, cloudy 6500, incandescent 3000, fluorescent 4000. The label's number is `tan(wide/2) / tan(fov/2)`, one decimal, without ".0".
- [ ] **Step 4:** `StreamEngine` and `CameraController` use `CameraCaps` with step 1's one lens and nothing extra, so behaviour does not change yet. Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: lens and control rules`.

### Task 3: Sound rules

**Produces:**
```swift
public struct Sending: Equatable {
    public private(set) var video: Bool, audio: Bool
    public init(video: Bool = true, audio: Bool = false)      // both false becomes video only
    public func with(video: Bool? = nil, audio: Bool? = nil) -> Sending       // unchanged when both would be off
}
public struct PcmChunker {
    public var muted = false
    public init()
    /// s16le mono 48 kHz in, whole 960-byte chunks out.
    public mutating func add(_ pcm: Data, ptsUs: Int64) -> [(ptsUs: Int64, pcm: Data)]
}
extension ServerCore { public func sendAudio(ptsUs: Int64, _ pcm: Data) }
public enum Problem { /* new, in this order after cameraInterrupted: */ case micDenied, micInterrupted }
```

- [ ] **Step 1: Failing tests** in `SoundTests.swift` and the existing files: port `SendingTest.kt` (not the install-age case), plus

```swift
func testChunkerCutsToTenMilliseconds()   // 1000 bytes then 920: two chunks of 960, pts t and t + 10_000
func testMutedSendsSilenceAtTheSamePace() // same count and pts, every byte 0
func testChunkerFollowsAGap()             // input 500 ms later: leftover bytes dropped, next pts = the new time
func testChunkerIgnoresJitter()           // input pts off by less than 50 ms: chunks stay exactly 10_000 apart
func testChunkerNeverGoesBack()           // input pts 500 ms earlier: next pts is still the last one + 10_000
func testAudioReachesOnlyAPairedClient()  // ServerCore: an AUDIO frame after AUTH_OK, none before
func testNoticePriority()                 // micDenied opens Settings and loses to cameraDenied
```

- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** Implement. Texts: "Pixe11 may not use the microphone. Turn Microphone on in Settings." and "The microphone is paused: a call or another app is using it."
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: sound rules`.

### Task 4: HEVC and sizes

**Consumes:** Task 1.
**Produces:**
```swift
extension VideoEncoder { static let codecs: [String] }        // ["h264"], plus "hevc" when a session can be made
extension CameraController {
    func apply(_ config: StreamConfig) async throws           // picks the format and frame rate
    var lenses: [CameraCaps] { get }                          // the default first; one until Task 6
}
```

- [ ] **Step 1:** Extend `simulator_test.sh` first: 1280x720@30, 3840x2160@30 at 40000, and HEVC when HELLO lists it, each through `probe_phone.py --stream`, 5 s each. The refused request becomes 4000x3000. Shorten the 60 s run to 20 s so the script does not grow.
- [ ] **Step 2:** `VideoEncoder`: codec from the config. HEVC uses the Main profile and sends VPS, SPS and PPS before each keyframe.
- [ ] **Step 3:** `CameraController.apply`: an 8-bit `420v` format of that size and speed, not HDR, not binned if there is a choice, then the lowest top speed. Offered sizes are 2160p, 1080p and 720p at 30 or 60, from the lens's own formats. H.264 is offered up to 4K30, HEVC up to 4K60. `SimulatorCamera` draws at the asked size and speed.
- [ ] **Step 4:** `StreamEngine` uses `ConfigFallback`. A config fails when the camera or the encoder refuses it, or when no frame leaves the encoder within 3 s while the camera is not interrupted. It has succeeded at the first frame sent. CONFIG is sent again after every change.
- [ ] **Step 5:** Push. Expected: "iPhone app builds" green, with the new sizes decoded. If the simulator has no HEVC encoder, the log says so and HEVC stays unproven.
- [ ] **Step 6:** Commit `iPhone app: HEVC, 720p, 4K and 60 fps`.

### Task 5: Microphone and the two switches

**Consumes:** `Sending`, `PcmChunker`, `sendAudio`.
**Produces:**
```swift
extension CameraController {
    var onSound: (CMSampleBuffer) -> Void                     // capture queue
    func setSending(_ sending: Sending) async throws          // adds or removes the camera and mic inputs
}
final class Microphone { func convert(_ sample: CMSampleBuffer) -> (ptsUs: Int64, pcm: Data)? }
extension StreamModel { @Published private(set) var sending: Sending; func set(video: Bool); func set(audio: Bool) async }
```

- [ ] **Step 1:** Extend `simulator_test.sh` first: start with `-send_audio YES` and run the probe with `--mic-test`. That passes only with sound first and silence after the mute. Then run with `-send_video NO -send_audio YES`: sound arrives and no video. The simulator plays a 440 Hz test tone through the same `PcmChunker`, not the Mac's microphone.
- [ ] **Step 2:** `Microphone`: `AVAudioConverter` to 48 kHz mono s16. Convert both video and audio times from the session's clock to the host clock with `CMSyncConvertTime`: the session's clock changes when a mic is added, and video time must not jump.
- [ ] **Step 3:** The switches, stored as `send_video` and `send_audio`. Mic on asks for permission the first time; a refusal gives `micDenied` and the switch goes back. Camera off stops the camera and the encoder, but `stream` and `switch_camera` still get a CONFIG. Mic off removes the mic input, so iOS's orange dot goes out. Each change sends a STATUS at once.
- [ ] **Step 4:** `mic{on:false}` mutes. `mic{on:true}` unmutes, and turns the Microphone switch on when it was off, with the permission question if needed. Each new client starts unmuted.
- [ ] **Step 5:** `ContentView`: "Send to PC" with the Camera and Mic switches, as sketched in the spec. `Info.plist`: "Pixe11 sends the microphone's sound to your PC."
- [ ] **Step 6:** Push. Expected: both iPhone jobs green, `mic muted: ... silent` in the log.
- [ ] **Step 7:** Commit `iPhone app: microphone and the Camera and Mic switches`.

### Task 6: Lenses and camera controls

**Consumes:** `ControlHandler`, `CameraCaps`, `apply`.
**Produces:**
```swift
extension CameraController {
    func select(_ id: String, _ config: StreamConfig) async throws
    func apply(_ settings: CameraSettings)                    // latest wins, on the session queue
}
```

- [ ] **Step 1:** `probe_phone.py`: `--send JSON`, may be repeated, sends that CONTROL message after the first CONFIG. Extend `simulator_test.sh`: a second lens `simulator-front` with its own picture; switch to it with `--camera` and compare the first frame's left bar; send one of each control command. The simulator camera logs the settings it gets, and the script looks for each value in the app log.
- [ ] **Step 2:** Lenses: `AVCaptureDevice.DiscoverySession` for wide, ultrawide and telephoto at the back, and wide at the front. The back wide lens is first. Ids are `uniqueID`. Zoom goes from 1 to the format's limit, at most 10. `focusMinDiopters` is 1000 / `minimumFocusDistance` (mm), nil when unknown or when the lens cannot lock its focus.
- [ ] **Step 3:** `CameraSettings+Device.swift`, one `lockForConfiguration` per change:

| Setting | AVFoundation call |
|---|---|
| zoom, torch | `videoZoomFactor`; `torchMode` |
| focus | diopters: `setFocusModeLocked(lensPosition:)`; point: `focusPointOfInterest` and `.autoFocus`; lock: `.locked`; else `.continuousAutoFocus` |
| exposure | `manualExposure`: `setExposureModeCustom`; lock: `.locked`; else `.continuousAutoExposure`, with the tap point and `setExposureTargetBias(ev / 3)` |
| white balance | `auto`: continuous; else preset or manual Kelvin through `deviceWhiteBalanceGains(for:)`, each gain clamped to 1...`maxWhiteBalanceGain` |
| stabilization | `.standard` or `.off` on the output connection |

- [ ] **Step 4:** `StreamEngine`: `ControlHandler.restart` checks the config with `fitTo` when the lens changes and returns false when nothing fits; the camera then moves on its own queue, and a failure there goes to `ConfigFallback`. A new client resets to the first lens. Settings go on again after every format or lens change. Rotation is observed for the new lens and sent at once.
- [ ] **Step 5:** Push. Expected: both iPhone jobs green, every command found in the app log.
- [ ] **Step 6:** Commit `iPhone app: lenses and camera controls`.

### Task 7: Interruptions, Dim and the final look

- [ ] **Step 1:** Camera or mic interrupted: STATUS goes on, the notice shows, and video comes back with a keyframe. An interrupted mic gives `micInterrupted`, not `micDenied`.
- [ ] **Step 2:** A late server problem after Stop is ignored (`StreamModel.set` returns early for server problems when not `running`). This is the minor left over from step 1.
- [ ] **Step 3:** Dim: a black cover over the whole screen with brightness 0.01. A tap ends it. Stop, an interruption and leaving the app also end it, and the old brightness comes back each time.
- [ ] **Step 4:** VoiceOver labels for the switches, Dim and the code. The layout must hold on an iPhone SE and at the largest text size: the screen scrolls when it does not fit. `simulator_test.sh` takes screenshots of live, Dim (launch argument) and the largest text size.
- [ ] **Step 5:** Push, then look at every screenshot. Expected: green, nothing cut off.
- [ ] **Step 6:** Commit `iPhone app: interruptions, Dim and final look`.

### Task 8: Docs and the open checks

- [ ] **Step 1:** `ios/README.md`: what works, and the iPhone checklist below. `README.md`, `CLAUDE.md`, `AGENTS.md`: only lines that are no longer true. `ROADMAP.md`: step 2 "written, tested in the simulator", still ❌.
- [ ] **Step 2:** PR description: what is proven and what is not.
- [ ] **Step 3:** Commit `iPhone app: step 2 docs`.
- [ ] **Step 4:** For whoever has an iPhone, later. Step 2 turns ✅ only after this:
  1. The six checks of step 1.
  2. Each lens: right label, upright in all four holds, switches without a disconnect.
  3. Each PC control changes the picture or is greyed out. ISO alone and shutter alone both work.
  4. Mic: refused, allowed, muted, switched off (orange dot goes out). Sound and picture match.
  5. 4K30, 1080p60 and 4K60 HEVC for 10 minutes each: real fps, and whether `hot` shows.
  6. A phone call during a stream: message, then picture and sound come back.
  7. Delay next to the Android app on the same Wi-Fi.
