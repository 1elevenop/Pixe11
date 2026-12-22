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

    let camera = CameraController()
    private let engine: StreamEngine
    private let path = NWPathMonitor()
    private let log = Logger(subsystem: "pixe11", category: "model")
    private var inBackground = false
    /// Goes up at each start and stop, so a start that waited for the user knows it is out of date.
    private var attempt = 0

    init() {
        engine = StreamEngine(camera: camera)
        code = engine.initialState.code
        failures = engine.initialState.failures
        engine.onState = { [weak self] state in
            self?.live = state.live
            self?.code = state.code
            self?.failures = state.failures
        }
        engine.onProblem = { [weak self] problem, on in self?.set(problem, on) }
        camera.onRotation = { [engine] in engine.setRotation($0) }
        camera.onInterrupted = { [weak self] on in
            guard let self else { return }
            set(.cameraInterrupted, on && running && !inBackground)
            if !on { engine.requestKeyframe() }   // the picture jumps: start clean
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
                    notice: notice(for: problems))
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

    func scenePhase(_ phase: ScenePhase) {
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
        let allowed = await AVCaptureDevice.requestAccess(for: .video)
        guard mine == attempt else { return }
        set(.cameraDenied, !allowed)
        guard allowed else {
            running = false
            return
        }
        UIApplication.shared.isIdleTimerDisabled = true
        engine.start()
        do {
            try await camera.start()
        } catch {
            log.error("camera: \(String(describing: error), privacy: .public)")
            if mine == attempt { set(.cameraFailed, true) }   // pairing still works, without a picture
        }
        // Stop may have come before the start was even queued: the camera must not stay on.
        if !running || inBackground { camera.stop() }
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
        camera.stop()
        engine.stop()
        problems.subtract([.cameraFailed, .cameraInterrupted, .portInUse, .localNetworkDenied])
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
