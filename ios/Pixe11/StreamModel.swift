import AVFoundation
import Network
import PhoneCamKit
import SwiftUI
import os

/// What the screen shows, and the app's life cycle: iOS stops the camera in the background, so the
/// server closes there and opens again when the app comes back.
@MainActor
final class StreamModel: ObservableObject {
    @Published private(set) var running = false
    @Published private(set) var live = false
    @Published private(set) var code: String
    @Published private(set) var address: String?
    @Published private(set) var failures: Int
    @Published private(set) var problems: Set<Problem> = []
    @Published private(set) var sending: Sending
    /// The screen is black to save power; the stream goes on.
    @Published private(set) var dimmed = false

    let camera = CameraController()
    private let engine: StreamEngine
    private let path = NWPathMonitor()
    private let log = Logger(subsystem: "pixe11", category: "model")
    private var inBackground = false
    /// Goes up at each start and stop, so a start that waited for the user knows it is out of date.
    private var attempt = 0

    private var brightness: CGFloat?
    private static let videoKey = "send_video", audioKey = "send_audio"

    init() {
        let stored = UserDefaults.standard
        stored.register(defaults: [Self.videoKey: true])
        sending = Sending(video: stored.bool(forKey: Self.videoKey), audio: stored.bool(forKey: Self.audioKey))
        engine = StreamEngine(camera: camera)
        code = engine.initialState.code
        failures = engine.initialState.failures
        engine.onState = { [weak self] state in
            self?.live = state.live
            self?.code = state.code
            self?.failures = state.failures
        }
        engine.onProblem = { [weak self] problem, on in
            guard let self, !on || (running && !inBackground) else { return }   // it came after Stop
            set(problem, on)
        }
        engine.onMicWanted = { [weak self] in
            guard let self, running else { return }
            Task { await self.send(audio: true) }
        }
        camera.onRotation = { [engine] in engine.setRotation($0) }
        camera.onInterrupted = { [weak self] paused in
            guard let self, running, !inBackground else { return }
            for problem in [Problem.cameraInterrupted, .micInterrupted] { set(problem, paused.contains(problem)) }
            if !paused.isEmpty { undim() }
            engine.setInterrupted(!paused.isEmpty)
        }
        path.pathUpdateHandler = { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshAddress() }   // the monitor runs on the main queue
        }
        path.start(queue: .main)
        refreshAddress()

        UIDevice.current.isBatteryMonitoringEnabled = true
        for name in [UIDevice.batteryLevelDidChangeNotification, UIDevice.batteryStateDidChangeNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.reportBattery() }
            }
        }
        reportBattery()
    }

    var screen: ScreenState {
        ScreenState(running: running, live: live, code: code, address: address, failures: failures,
                    notice: notice(for: problems), sending: sending, dimmed: dimmed)
    }

    func start() async {
        guard !running else { return }
        running = true
        await open()
    }

    func stop() {
        running = false
        close()
    }

    /// The Camera and Microphone switches. The last one on stays on.
    func send(video: Bool? = nil, audio: Bool? = nil) async {
        let wanted = sending.with(video: video, audio: audio)
        guard wanted != sending else { return }
        // Only for what is switched on now: a refused camera must not block the microphone.
        if wanted.video, !sending.video {
            guard await permission(.video) else { return }
        }
        if wanted.audio, !sending.audio {
            guard await permission(.audio) else { return }
        }
        // The other switch may have moved while iOS asked the user.
        sending = sending.with(video: video, audio: audio)
        UserDefaults.standard.set(sending.video, forKey: Self.videoKey)
        UserDefaults.standard.set(sending.audio, forKey: Self.audioKey)
        if !sending.video { problems.subtract([.cameraDenied, .cameraInterrupted, .cameraFailed]) }
        if !sending.audio { problems.subtract([.micDenied, .micInterrupted]) }
        engine.setSending(sending)
    }

    func dim() {
        guard running, !dimmed else { return }
        dimmed = true
        brightness = display?.brightness
        display?.brightness = 0.01
    }

    func undim() {
        guard dimmed else { return }
        dimmed = false
        if let brightness { display?.brightness = brightness }
    }

    private var display: UIScreen? {
        UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first?.screen
    }

    func scenePhase(_ phase: ScenePhase) {
        if phase != .active { undim() }
        switch phase {
        case .background:
            log.notice("in the background")
            inBackground = true
            if running { closeInBackground() }
        case .active where inBackground:
            log.notice("back in front")
            inBackground = false
            refreshAddress()
            if running { Task { await open() } }
        default:
            break
        }
    }

    private func open() async {
        guard running, !inBackground else { return }
        attempt += 1
        let mine = attempt
        let camera = sending.video ? await permission(.video) : true
        let mic = sending.audio ? await permission(.audio) : true
        guard mine == attempt else { return }
        guard let permitted = sending.permitted(camera: camera, mic: mic) else {
            running = false
            return
        }
        sending = permitted
        UIApplication.shared.isIdleTimerDisabled = true
        engine.start(sending)
    }

    /// Asks the user the first time. A refusal shows in the notice.
    private func permission(_ type: AVMediaType) async -> Bool {
        #if targetEnvironment(simulator)
        return true   // the test picture and tone need no permission
        #else
        let allowed = await AVCaptureDevice.requestAccess(for: type)
        set(type == .video ? .cameraDenied : .micDenied, !allowed)
        return allowed
        #endif
    }

    /// iOS may pause the app at once, and then the port stays open with nobody behind it: the PC
    /// would wait instead of trying again. So ask for the moment it takes to really close.
    private func closeInBackground() {
        let task = UIApplication.shared.beginBackgroundTask(withName: "close the server")
        close()
        Task {
            try? await Task.sleep(for: .seconds(1))
            UIApplication.shared.endBackgroundTask(task)
        }
    }

    private func close() {
        attempt += 1
        UIApplication.shared.isIdleTimerDisabled = false
        undim()
        engine.stop()
        problems.subtract([.cameraFailed, .cameraInterrupted, .micInterrupted, .portInUse, .localNetworkDenied])
    }

    private func set(_ problem: Problem, _ on: Bool) {
        if on { problems.insert(problem) } else { problems.remove(problem) }
    }

    private func refreshAddress() {
        address = Self.localAddress()
        set(.noWiFi, address == nil)
    }

    private func reportBattery() {
        let device = UIDevice.current
        engine.setBattery(percent: Int((max(0, device.batteryLevel) * 100).rounded()),
                          charging: device.batteryState == .charging || device.batteryState == .full)
    }

    /// The IPv4 address on Wi-Fi (en0), else on this iPhone's own hotspot (bridge100).
    private static func localAddress() -> String? {
        var list: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&list) == 0 else { return nil }
        defer { freeifaddrs(list) }
        var found: [String: String] = [:]
        for entry in sequence(first: list, next: { $0?.pointee.ifa_next }) {
            guard let entry, let address = entry.pointee.ifa_addr, address.pointee.sa_family == UInt8(AF_INET) else { continue }
            var text = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(address, socklen_t(address.pointee.sa_len), &text, socklen_t(text.count),
                              nil, 0, NI_NUMERICHOST) == 0 else { continue }
            found[String(cString: entry.pointee.ifa_name)] = String(cString: text)
        }
        return found["en0"] ?? found["bridge100"]
    }
}
