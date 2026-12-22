import AVFoundation
import Foundation
import PhoneCamKit
import os

/// Joins the server, the camera and the encoder. All its state lives on one serial queue; the
/// encoder runs only while a PC is paired.
final class StreamEngine {
    struct State: Equatable {
        var live = false
        var code: String
        var failures: Int
    }

    /// On the main queue.
    var onState: (State) -> Void = { _ in }
    /// A server problem appeared or is gone. On the main queue.
    var onProblem: (Problem, Bool) -> Void = { _, _ in }

    private static let codecs = ["h264"]
    private static let codeKey = "pairing_code", failuresKey = "pairing_failures"

    private let queue = DispatchQueue(label: "pixe11.server", qos: .userInteractive)
    private let log = Logger(subsystem: "pixe11", category: "engine")
    private let camera: CameraController
    private let core: ServerCore
    private let listener: StreamListener
    private var state: State {
        didSet { if state != oldValue { DispatchQueue.main.async { [state, onState] in onState(state) } } }
    }
    private var config = StreamConfig()
    private var encoder: VideoEncoder?
    private var encoderNumber = 0
    private var timer: DispatchSourceTimer?
    private var rotation: Int?
    private var battery = (percent: 0, charging: false)
    private var sentFrames = 0, sentBytes = 0, countedSince = DispatchTime.now()

    init(camera: CameraController) {
        self.camera = camera
        let stored = UserDefaults.standard
        let code = stored.string(forKey: Self.codeKey) ?? newPairingCode()
        stored.set(code, forKey: Self.codeKey)
        let failures = stored.integer(forKey: Self.failuresKey)
        state = State(code: code, failures: failures)
        core = ServerCore(code: code, failures: failures) {
            Int64(clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1_000_000)   // goes on while the iPhone sleeps
        }
        listener = StreamListener(core: core, queue: queue)
        core.delegate = self
        listener.onProblem = { [weak self] problem, on in
            DispatchQueue.main.async { self?.onProblem(problem, on) }
        }
        camera.onFrame = { [weak self] buffer, time in
            self?.queue.async { self?.encode(buffer, time) }
        }
    }

    var initialState: State { queue.sync { state } }

    func start() {
        queue.async { [self] in
            guard timer == nil else { return }
            sendConfig()
            listener.start()
            let timer = DispatchSource.makeTimerSource(queue: queue)
            timer.schedule(deadline: .now() + 1, repeating: 1)
            timer.setEventHandler { [weak self] in self?.sendStatus(measured: true) }
            timer.resume()
            self.timer = timer
        }
    }

    /// Returns when the connection is closed: iOS may suspend the app right after.
    func stop() {
        queue.sync {
            timer?.cancel()
            timer = nil
            listener.stop()
            stopEncoder()
            state.live = false
        }
    }

    func requestKeyframe() {
        queue.async { self.encoder?.requestKeyframe() }
    }

    func setBattery(percent: Int, charging: Bool) {
        queue.async { self.battery = (percent, charging) }
    }

    func setRotation(_ degrees: Int) {
        queue.async { [self] in
            guard rotation != degrees else { return }
            rotation = degrees
            sendStatus(measured: false)
        }
    }

    // MARK: on the queue

    private func sendConfig() {
        core.setConfig(config.json(camera: camera.info?.id ?? "0"))
    }

    private func encode(_ buffer: CVPixelBuffer, _ time: CMTime) {
        if let encoder, !encoder.encode(buffer, time) { stopEncoder() }   // the 1 s timer makes a new one
    }

    private func startEncoder() {
        stopEncoder()
        encoderNumber += 1
        let number = encoderNumber
        (sentFrames, sentBytes, countedSince) = (0, 0, .now())
        lastRates = (0, 0)
        do {
            encoder = try VideoEncoder(config) { [weak self] keyframe, ptsUs, data in
                self?.queue.async { self?.send(keyframe, ptsUs, data, from: number) }
            }
        } catch {
            log.error("no encoder: \(String(describing: error), privacy: .public)")
        }
    }

    private func stopEncoder() {
        encoder?.stop()
        encoder = nil
    }

    private func send(_ keyframe: Bool, _ ptsUs: Int64, _ data: Data, from number: Int) {
        guard encoder != nil, number == encoderNumber else { return }   // a frame of the previous encoder
        core.sendVideo(keyframe: keyframe, ptsUs: ptsUs, data)
        sentFrames += 1
        sentBytes += data.count
    }

    private var lastRates = (fps: 0.0, kbps: 0)

    private func sendStatus(measured: Bool) {
        if measured {
            if encoder == nil, core.hasClient { startEncoder() }   // it failed before: try again
            let now = DispatchTime.now()
            let seconds = Double(now.uptimeNanoseconds - countedSince.uptimeNanoseconds) / 1e9
            if seconds > 0.5 {
                lastRates = ((Double(sentFrames) / seconds * 10).rounded() / 10, Int(Double(sentBytes) * 8 / 1000 / seconds))
                (sentFrames, sentBytes, countedSince) = (0, 0, now)
            }
        }
        let hot = ProcessInfo.processInfo.thermalState.rawValue >= ProcessInfo.ThermalState.serious.rawValue
        core.sendStatus(Status(battery: battery.percent, charging: battery.charging, fps: lastRates.fps,
                               bitrateKbps: lastRates.kbps, hot: hot, rotation: rotation, audio: false, video: true).json())
    }
}

extension StreamEngine: ServerDelegate {
    func hello() -> [String: Any] {
        helloJSON(cameras: camera.info.map { [$0] } ?? [], codecs: Self.codecs)
    }

    func clientReady() {
        state.live = true
        startEncoder()
        sendStatus(measured: false)   // at once, so the picture is upright from the first frame
    }

    func clientGone() {
        state.live = false
        stopEncoder()
    }

    func keyframeNeeded() {
        encoder?.requestKeyframe()
    }

    func control(_ message: [String: Any]) {
        switch message["cmd"] as? String {
        case "keyframe":
            encoder?.requestKeyframe()
        case "stream":
            let wanted = config.merged(message)
            if let problem = wanted.problem(sizes: [CameraController.size], codecs: Self.codecs) {
                log.info("can't stream \(problem, privacy: .public)")
                sendConfig()
            } else {
                let changed = wanted != config
                config = wanted
                sendConfig()
                if changed { startEncoder() }
            }
        case "switch_camera":
            sendConfig()   // there is only one camera: tell the PC which
        default:
            break   // step 2 of the iPhone app
        }
    }

    func failuresChanged(_ count: Int) {
        UserDefaults.standard.set(count, forKey: Self.failuresKey)
        state.failures = count
    }

    func rotatedCode() -> String {
        let code = newPairingCode(avoiding: state.code)
        UserDefaults.standard.set(code, forKey: Self.codeKey)
        state.code = code
        return code
    }
}
