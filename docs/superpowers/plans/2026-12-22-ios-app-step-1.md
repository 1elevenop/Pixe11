# iPhone app, step 1 (Wi-Fi video) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The PC app lists an iPhone, pairs with its 4-digit code and shows its back camera upright at 1080p30.

**Architecture:** All rules live in `PhoneCamKit`, a Foundation-only Swift package that is tested on Linux. The app target is a thin layer over Apple's frameworks: capture, encoder, `NWListener`, SwiftUI. The server is a state machine (`ServerCore`) that sees connections through a protocol, so its tests need no network.

**Tech Stack:** Swift 5 language mode, SwiftUI, AVFoundation, VideoToolbox, Network.framework, XCTest, GitHub Actions (macOS).

**Spec:** `docs/superpowers/specs/2026-12-22-ios-app-design.md`. Wire format: `protocol.md`.

## Global Constraints

- iOS 17 minimum, iPhone only, portrait screen. Bundle id `io.github.1elevenop.pixe11`.
- No third-party Swift packages. `PhoneCamKit` imports Foundation only.
- Nothing under `android/` or `pc/phonecam/` changes.
- TCP 4747, Bonjour `_phonecam._tcp`, 1080p30 H.264 at 16 Mbit/s, SDR BT.709 video range.
- No team id, certificate or profile is committed.
- `ROADMAP.md` marks change in the same change as the work.

## Review Focus

1. The user refuses camera or local network access: the app says which one and opens iOS Settings (Task 6, `testNoticePriority`).
2. The app goes to the background while streaming, then returns: the PC reconnects without a new code (Task 5, `testRestartAfterStop`).
3. The PC asks for something step 1 can't do (4K, HEVC, another camera): the stream goes on and CONFIG is sent again (Task 4, `testUnsupportedStreamIsRejected`; Task 5, `testControlReachesDelegate`).
4. Network data arrives split or several messages at once (Task 1, `testParserHandlesSplitAndJoinedFrames`).
5. A second PC, or the same PC after a lost connection, pairs while the first is still "connected": the new one wins (Task 5, `testNewClientReplacesOld`).

## Files

| File under `ios/` | Holds |
|---|---|
| `PhoneCamKit/Package.swift` | Tools version 5.9, one library, one test target |
| `PhoneCamKit/Sources/PhoneCamKit/Wire.swift` | Message types, framing, incremental parser |
| `.../Pairing.swift` | `AuthThrottle`, `newPairingCode` |
| `.../SendQueue.swift` | Outgoing queue |
| `.../Messages.swift` | `StreamConfig`, HELLO, STATUS, CONTROL parsing |
| `.../AnnexB.swift` | Encoder output to Annex-B |
| `.../ServerCore.swift` | Pairing and session rules over `Link` |
| `.../Notice.swift` | Which problem the screen shows |
| `Pixe11.xcodeproj/project.pbxproj` | Hand-written, `objectVersion = 77`, synchronized folder groups, so new files need no edit |
| `Config/{Base,Version}.xcconfig`, `Config/Signing.example.xcconfig` | Settings, version, team id example |
| `Pixe11/` | `Pixe11App`, `StreamModel`, `ContentView`, `PreviewView`, `Theme`, `CameraController`, `VideoEncoder`, `StreamListener`, `Info.plist`, `Assets.xcassets`, `Fonts/` |

Also `.github/workflows/ci-ios.yml`, and `ios/README.md` (how to run it on an iPhone).

Every Linux test run is `swift test --package-path ios/PhoneCamKit`. Install the current stable Swift toolchain for
Ubuntu 24.04 from swift.org in the scratchpad, outside the repo, and check its signature.

---

### Task 1: Package, framing and its CI job

**Produces:**
```swift
public enum MsgType: UInt8 { case hello = 1, auth, authOK, authFail, video, audio, control, status, config }
public enum WireError: Error, Equatable { case unknownType(UInt8), tooLarge(Int) }
public enum Wire {
    public static let maxPayload = 8 * 1024 * 1024
    public static func frame(_ type: MsgType, _ payload: Data) -> Data
    public static func json(_ type: MsgType, _ object: [String: Any]) -> Data   // compact UTF-8, slashes not escaped
    public static func video(keyframe: Bool, ptsUs: Int64, _ annexB: Data) -> Data   // payload only
    public static func audio(ptsUs: Int64, _ pcm: Data) -> Data                      // payload only
}
public struct FrameParser {
    public init(maxPayload: Int = Wire.maxPayload)
    public var maxPayload: Int                          // raised after pairing
    public mutating func append(_ data: Data)
    public mutating func next() throws -> (MsgType, Data)?   // nil: needs more bytes
}
```

- [ ] **Step 1: Failing tests** in `Tests/PhoneCamKitTests/WireTests.swift`
  - `testGoldenVectors`: load `protocol/vectors.json` (path from `#filePath`); `frame` gives each `frame_hex`, and the parser gives back type and payload.
  - `testParserHandlesSplitAndJoinedFrames`: two frames fed one byte at a time give 2 messages; both in one `append` give 2 messages.
  - `testParserRejects`: type 0 and 10 throw `.unknownType`; length `0xFFFFFFFF` throws `.tooLarge` from the 5-byte header alone; with `maxPayload: 1024`, 1024 passes and 1025 throws.
- [ ] **Step 2:** Run. Expected: does not compile, `Wire` not found.
- [ ] **Step 3:** Implement `Wire.swift`. Build integers byte by byte; `Data` slices do not start at index 0.
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** `ci-ios.yml`: same triggers and shape as `ci-android.yml`, with paths `ios/**`, `protocol/**`, `VERSION` and itself. Job "iPhone rules" on `macos-latest` runs the package tests.
- [ ] **Step 6:** Commit `iPhone app: wire protocol in Swift`.

### Task 2: Pairing rules

**Produces:**
```swift
public struct AuthThrottle {
    public init(initialFailures: Int = 0)
    public private(set) var failures: Int
    public func lockoutRemaining(now: Int64) -> Int64          // ms
    public mutating func failed(now: Int64) -> Bool            // true: rotate the code
    public mutating func succeeded()
}
public func newPairingCode(avoiding old: String? = nil) -> String
```

- [ ] **Step 1: Failing tests** `PairingTests.swift`: port every case of `AuthThrottleTest.kt`. It must cover: 5th failure 30 000 ms, 10th 60 000 ms, cap 3 600 000 ms, `failed` true at 20 and 40, `succeeded` resets, `initialFailures: 19` rotates on the next one. `testCode`: 1000 codes are all 4 ASCII digits and never equal `avoiding`.
- [ ] **Step 2:** Run. Expected: does not compile.
- [ ] **Step 3:** Implement with `SystemRandomNumberGenerator`.
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: pairing rules`.

### Task 3: Send queue

The Android queue blocks a writer thread. `NWConnection` calls back when a send is done, so this one is pulled.

**Produces:**
```swift
public final class SendQueue {                         // not thread-safe: the server queue owns it
    public init(clock: @escaping () -> Int64)          // ms; limits 200 ms, 4 MiB, 3000 ms
    public var onNeedKeyframe: () -> Void
    public var onDead: () -> Void
    public func offerVideo(keyframe: Bool, _ frame: Data)
    public func offerOther(_ frame: Data)
    public func waitForKeyframe()
    public func next() -> Data?
    public func close()
}
```

- [ ] **Step 1: Failing tests** `SendQueueTests.swift`: port `SendQueueTest.kt` except the cases about blocking and thread interruption. Must cover: stale at 201 ms drops all video and asks for one keyframe; audio and control survive; a keyframe that triggers the drop is itself sent and asks for nothing; the 4 MiB limit; `onDead` once after 3000 ms; no output after `close`.
- [ ] **Step 2:** Run. Expected: does not compile.
- [ ] **Step 3:** Implement. Fire callbacks after the state is updated, because they may call back into the queue.
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: send queue`.

### Task 4: Messages and Annex-B

**Produces:**
```swift
public struct SizeCap: Equatable { public let width, height, maxFps: Int }
public struct StreamConfig: Equatable {
    public var width = 1920, height = 1080, fps = 30, bitrateKbps = 16000, codec = "h264"
    public func json(camera: String) -> [String: Any]
    public func merged(_ control: [String: Any]) -> StreamConfig
    public func problem(sizes: [SizeCap], codecs: [String]) -> String?   // nil: can stream
}
public struct CameraInfo { public let id, facing, label: String; public let sizes: [SizeCap] }
public func helloJSON(cameras: [CameraInfo], codecs: [String]) -> [String: Any]
public struct Status { public var battery: Int, charging: Bool, fps: Double, bitrateKbps: Int, hot: Bool, rotation: Int?, audio: Bool, video: Bool
    public func json() -> [String: Any] }
public func annexB(lengthPrefixed: Data, parameterSets: [Data]) -> Data?   // sets only for a keyframe; nil: damaged input
```

- [ ] **Step 1: Failing tests**
  - `testConfigJSON`: keys and values exactly as CONFIG in `protocol.md`, with `camera`.
  - `testUnsupportedStreamIsRejected`: with sizes `[1920,1080,30]` and `["h264"]`, `problem` is nil for the default and not nil for 3840x2160, 60 fps, `hevc`, 3999 and 50001 kbit/s. Wrong value types in `merged` keep the old value.
  - `testHello`: one camera; `sizes` and `codec_sizes.h264` are `[[1920,1080,30]]`; controls step 1 lacks are `zoom [1,1]`, `torch/ois/eis/manual_wb false`, `iso/shutter_ns/focus_min_diopters null`, `ev [0,0]`, `ev_step 0`.
  - `testStatus`: no `temp_c` ever; `hot` only when true; `audio`/`video` only when false; `rotation` only when known and one of 0/90/180/270.
  - `testAnnexB`: lengths become `00 00 00 01`; a keyframe starts with SPS then PPS; a length past the end, or 1-3 bytes left over, gives nil.
- [ ] **Step 2:** Run. Expected: does not compile.
- [ ] **Step 3:** Implement `Messages.swift` and `AnnexB.swift`.
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** `protocol.md`: `temp_c` is optional; an iPhone leaves it out because iOS does not report it. Check the PC: `pipeline.py` and `ui.py` read it only when present; add a STATUS without it to a PC test if none has one.
- [ ] **Step 6:** Commit `iPhone app: messages; temp_c is optional`.

### Task 5: Server rules

**Consumes:** Tasks 1-4.
**Produces:**
```swift
public protocol Link: AnyObject {
    func send(_ data: Data, done: @escaping () -> Void)   // done: ready for the next one
    func finish(sending data: Data)                       // send, then close
    func close()
}
public protocol ServerDelegate: AnyObject {               // all on the server queue
    func hello() -> [String: Any]
    func clientReady()
    func clientGone()                                     // not for a replaced client, not after stop
    func keyframeNeeded()
    func control(_ message: [String: Any])
    func failuresChanged(_ count: Int)                    // store it
    func rotatedCode() -> String                          // new code, already stored
}
public final class ServerCore {
    public init(code: String, failures: Int, clock: @escaping () -> Int64)
    public weak var delegate: ServerDelegate?
    public private(set) var code: String
    public var hasClient: Bool { get }
    public func opened(_ link: Link)
    public func received(_ data: Data, from link: Link)
    public func closed(_ link: Link)
    public func tick()                                    // every second: closes links unpaired for 5000 ms
    public func setConfig(_ json: [String: Any])          // cached, and sent now to a client
    public func sendVideo(keyframe: Bool, ptsUs: Int64, _ annexB: Data)
    public func sendStatus(_ json: [String: Any])
    public func stop()                                    // closes every link; opened() works again afterwards
}
```

- [ ] **Step 1: Failing tests** `ServerCoreTests.swift` with a `FakeLink` that records sends and holds `done`. Use `StreamServerTest.kt` as the source of cases.
  - `testPairingOrder`: right code gives AUTH_OK, HELLO, CONFIG, in that order, then a keyframe request; a delta frame before the first keyframe is not sent.
  - `testNothingBeforePairing`: video, status and config offered to an unpaired link send nothing.
  - `testWrongCode`: AUTH_FAIL `{"reason":"bad_code"}`, closed, `failuresChanged(1)`. A first message that is not AUTH, or is bad JSON, never pairs.
  - `testLockout`: after 5 wrong codes, the right code gets `rate_limited` with `retry_after_s` 30 and is not counted; at 30 001 ms it pairs and `failuresChanged(0)` fires.
  - `testRotation`: the 20th wrong code calls `rotatedCode` once; the old code then fails.
  - `testNewClientReplacesOld`: the old link closes, `clientGone` is not called, video goes to the new link only.
  - `testLimits`: the 5th unpaired link is closed at once; an unpaired link closes at 5000 ms; an AUTH payload of 1025 bytes closes the link.
  - `testControlReachesDelegate`: a CONTROL arrives as a dictionary; bad JSON is skipped and the link stays open; an unknown type closes it.
  - `testOneSendAtATime`: a second frame waits for `done`.
  - `testRestartAfterStop`: `stop` closes all links with no `clientGone`; the same code pairs again afterwards.
- [ ] **Step 2:** Run. Expected: does not compile.
- [ ] **Step 3:** Implement. Compare codes without stopping at the first different digit, as Android does.
- [ ] **Step 4:** Run. Expected: pass.
- [ ] **Step 5:** Commit `iPhone app: server rules`.

### Task 6: The app opens

**Produces:** a built app with its idle screen, and
```swift
public enum Problem: CaseIterable { case cameraDenied, localNetworkDenied, portInUse, cameraInterrupted, noWiFi }
public struct Notice: Equatable { public let text: String; public let opensSettings: Bool }
public func notice(for problems: Set<Problem>) -> Notice?   // the first one, in the order above
enum Theme { static let accent, background, panel, line, text, textSecondary: Color; static func sans(_ size: CGFloat) -> Font; static func mono(_ size: CGFloat) -> Font }
```

- [ ] **Step 1: Failing tests** `testNoticePriority` (denied camera wins over no Wi-Fi; only the two "denied" cases open Settings; none gives nil) and `testVersionMatches` (`MARKETING_VERSION` in `Version.xcconfig` equals the root `VERSION`; `CURRENT_PROJECT_VERSION` is major·10000+minor·100+patch).
- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** `Notice.swift` and the xcconfig files. `Base.xcconfig` includes `Version.xcconfig` and `#include? "Signing.xcconfig"`; the latter goes in `.gitignore`.
- [ ] **Step 4:** The project, with `PhoneCamKit` as a local package and a shared scheme `Pixe11`. `Info.plist`: camera text "Pixe11 sends the camera picture to your PC.", local network text "Pixe11 sends video to your PC over your Wi-Fi.", `NSBonjourServices` `_phonecam._tcp`, portrait only, the four Geist fonts copied from `pc/phonecam/fonts` with their licence. App icon from `art/mascot/bunny-logo.png`, 1024 px and without transparency, made by a new output in `pc/tools/make_mascot_assets.py`.
- [ ] **Step 5:** `ContentView` as sketched in the spec, without the mic row and Dim (step 2). Colours are the Midnight and Light values of `pc/phonecam/theme.py`.
- [ ] **Step 6:** CI job "iPhone app builds": `xcodebuild build -project ios/Pixe11.xcodeproj -scheme Pixe11 -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO`. Push. Expected: both iPhone jobs green.
- [ ] **Step 7:** Commit `iPhone app: project and idle screen`.

### Task 7: Camera and encoder

**Produces:**
```swift
final class CameraController: NSObject {
    let session: AVCaptureSession
    var onFrame: (CVPixelBuffer, CMTime) -> Void          // capture queue
    var onRotation: (Int) -> Void                         // 0/90/180/270
    var onInterrupted: (Bool) -> Void
    var info: CameraInfo? { get }                         // back wide camera; id = uniqueID, label "Back"
    func start() throws
    func stop()
}
final class VideoEncoder {
    init(_ config: StreamConfig, onOutput: @escaping (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void) throws
    func encode(_ buffer: CVPixelBuffer, _ time: CMTime)
    func requestKeyframe()
    func stop()                                           // no output after it returns
}
```

- [ ] **Step 1:** `CameraController`: `builtInWideAngleCamera`, back. Pick a 1920x1080 `420v` format that is not HDR and allows 30 fps; fix both frame durations to 1/30. Late frames are discarded. The output connection's rotation angle stays 0. Rotation comes from `RotationCoordinator.videoRotationAngleForHorizonLevelCapture`, observed and rounded to a quadrant.
- [ ] **Step 2:** `VideoEncoder`: `VTCompressionSession` with `RealTime` true, `AllowFrameReordering` false, High profile, `MaxKeyFrameIntervalDuration` 2, average bitrate from the config with a one-second `DataRateLimits` of 1.5 times that, BT.709. Parameter sets come from each keyframe's format description, through `annexB`. A keyframe request sets `ForceKeyFrame` on the next frame.
- [ ] **Step 3:** Push. Expected: "iPhone app builds" green. There is no camera in the simulator, so Task 9 is the real test.
- [ ] **Step 4:** Commit `iPhone app: camera and encoder`.

### Task 8: Listener and wiring

**Consumes:** `ServerCore`, `CameraController`, `VideoEncoder`, `notice(for:)`.
**Produces:**
```swift
final class StreamListener {                              // owns ServerCore on one serial queue
    init(core: ServerCore, queue: DispatchQueue)
    var onProblem: (Problem, Bool) -> Void                // localNetworkDenied, portInUse
    func start(); func stop()
}
@MainActor final class StreamModel: ObservableObject {
    @Published private(set) var running, live: Bool
    @Published private(set) var code: String, address: String?, failures: Int, problems: Set<Problem>
    func start() async; func stop(); func scenePhase(_ phase: ScenePhase)
}
```

- [ ] **Step 1:** `StreamListener`: `NWListener` on 4747 with `noDelay` and Bonjour service name "iPhone". Each `NWConnection` becomes a `Link`. `kDNSServiceErr_PolicyDenied` means local network denied; `EADDRINUSE` means port in use. A 1 s timer calls `tick`.
- [ ] **Step 2:** `StreamModel`: code and failure count in `UserDefaults`. The camera runs while the preview shows or a client is paired; the encoder only while a client is paired. STATUS every second (battery, real fps and bitrate, `hot` at `.serious` or `.critical`, `audio: false`) and at once when rotation changes. `stream` and `switch_camera` that can't be done get the current CONFIG again; `keyframe` works; other commands are ignored.
- [ ] **Step 3:** Life cycle: no auto-lock while running. In the background, stop listener, camera and encoder and remember "running"; start them again in the foreground. `NWPathMonitor` keeps the Wi-Fi address and `noWiFi` current. Stop turns the camera off.
- [ ] **Step 4:** Push. Expected: all iPhone jobs green, no new compiler warnings.
- [ ] **Step 5:** Commit `iPhone app: streams over Wi-Fi`.

### Task 9: Test on the iPhone, and docs

- [ ] **Step 1:** `ios/README.md`: open the project in Xcode, copy `Signing.example.xcconfig` to `Signing.xcconfig` and put in the team id, turn on Developer Mode on the iPhone, Run, trust the developer. Say that a free account's install stops after 7 days.
- [ ] **Step 2:** `CLAUDE.md` and `AGENTS.md`: an `ios/` line, the test command, and which code can be tested on Linux. `README.md`: "iPhone app in development", no download link.
- [ ] **Step 3:** The user checks on the iPhone and reports:
  1. The PC lists "iPhone"; a wrong code is refused and the right one connects.
  2. The picture is upright in all four ways of holding the phone.
  3. `uv run python tools/probe_phone.py <ip> <code>` decodes, and a 10-minute stream stays at 29 fps or more.
  4. Home screen and back: the PC reconnects by itself.
  5. Camera refused in iOS Settings: the message and button show.
  6. The camera light goes off after Stop.
- [ ] **Step 4:** Fix what fails; then put the measured numbers in `ROADMAP.md` and mark step 1 ✅. It stays ❌ until the user has reported.
- [ ] **Step 5:** Commit `iPhone app: step 1 checked on an iPhone`.
