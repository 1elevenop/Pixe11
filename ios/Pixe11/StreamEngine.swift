import AVFoundation
import Foundation
import PhoneCamKit
import os

/// Joins the server, the camera, the microphone and the encoder. All its state lives on one serial queue;
/// the encoder runs only while a PC is paired.
final class StreamEngine {
    struct State: Equatable {
        var live = false
        var code: String
        var failures: Int
    }

    /// On the main queue.
    var onState: (State) -> Void = { _ in }
    /// A problem of the server or the camera appeared or is gone. On the main queue.
    var onProblem: (Problem, Bool) -> Void = { _, _ in }

    /// The PC switched the microphone on, but the phone does not send it. On the main queue.
    var onMicWanted: () -> Void = {}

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
    private var fallback = ConfigFallback()
    private var sending = Sending()
    private var chunker = PcmChunker()
    /// Between `start` and `stop`.
    private var running = false
    private var cameraNumber = 0
    /// The camera runs with the present config; older frames are dropped.
    private var cameraReady = false
    private var interrupted = false
    /// Seconds the encoder has run without giving a frame. Nil once it gave one, or when nothing is left to try.
    /// Counted by the timer, so time in which this queue was blocked does not count.
    private var secondsWithoutPicture: Int?
    #if targetEnvironment(simulator)
    private static let patience = 30   // the encoder is software there, and slow to start
    #else
    private static let patience = 3
    #endif
    private lazy var controls = ControlHandler(
        caps: camera.lenses.first ?? CameraCaps(id: "0", facing: "back", label: "Back", sizes: [:]),
        lookup: { [camera] id in camera.lenses.first { $0.id == id } },
        config: { [unowned self] in config },
        onSettings: { [camera] in camera.apply($0) },
        restart: { [unowned self] in change(to: $0, lens: $1) })
    private var lens = ""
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
        listener.onProblem = { [weak self] in self?.report($0, $1) }
        camera.onFrame = { [weak self] buffer, time in
            self?.queue.async { self?.encode(buffer, time) }
        }
        camera.onSound = { [weak self] ptsUs, pcm in
            self?.queue.async { self?.send(ptsUs, pcm) }
        }
        lens = camera.lenses.first?.id ?? "0"
    }

    var initialState: State { queue.sync { state } }

    func start(_ sending: Sending) {
        queue.async { [self] in
            self.sending = sending
            guard timer == nil else { return }
            running = true
            interrupted = false
            fallback.newEpisode()
            sendConfig()
            runCamera()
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
            running = false
            cameraNumber += 1   // a late answer of the camera no longer counts
            cameraReady = false
            controls.torchOff()
            camera.run(nil)
            listener.stop()
            stopEncoder()
            state.live = false
        }
    }

    /// What to send from now on. Off really stops the work.
    func setSending(_ sending: Sending) {
        queue.async { [self] in
            guard sending != self.sending else { return }
            let videoChanged = sending.video != self.sending.video
            self.sending = sending
            guard running else { return }
            runCamera()
            if videoChanged {
                sendConfig()
                if sending.video, core.hasClient { startEncoder() } else { stopEncoder() }
            }
            sendStatus(measured: false)
        }
    }

    /// iOS paused the camera, or it is back.
    func setInterrupted(_ on: Bool) {
        queue.async { [self] in
            interrupted = on
            if secondsWithoutPicture != nil { secondsWithoutPicture = 0 }
            if !on { encoder?.requestKeyframe() }   // the picture jumps: start clean
        }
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

    private func report(_ problem: Problem, _ on: Bool) {
        DispatchQueue.main.async { self.onProblem(problem, on) }
    }

    private func sendConfig() {
        core.setConfig(config.json(camera: lens))
    }

    private func encode(_ buffer: CVPixelBuffer, _ time: CMTime) {
        guard cameraReady, CVPixelBufferGetWidth(buffer) == config.width, CVPixelBufferGetHeight(buffer) == config.height else { return }
        encoder?.encode(buffer, time)
    }

    /// `again`: after a failure, so the time without a picture goes on counting.
    private func startEncoder(again: Bool = false) {
        let seconds = again ? secondsWithoutPicture : nil
        stopEncoder()
        encoderNumber += 1
        let number = encoderNumber
        (sentFrames, sentBytes, countedSince) = (0, 0, .now())
        lastRates = (0, 0)
        secondsWithoutPicture = seconds ?? 0
        encoder = VideoEncoder(config, onOutput: { [weak self] keyframe, ptsUs, data in
            self?.queue.async { self?.send(keyframe, ptsUs, data, from: number) }
        }, onFailure: { [weak self] error, whileStarting in
            self?.queue.async { self?.encoderFailed(error, whileStarting, number) }
        })
    }

    private func encoderFailed(_ error: VideoEncoder.Failure, _ whileStarting: Bool, _ number: Int) {
        guard encoder != nil, number == encoderNumber else { return }
        log.error("encoder: \(String(describing: error), privacy: .public)")
        encoder = nil   // the 1 s timer makes a new one
        if whileStarting { fallBack() }
    }

    private func stopEncoder() {
        encoder?.stop()
        encoder = nil
        secondsWithoutPicture = nil
    }

    /// The microphone records only while a PC is paired. The camera runs before that, for the preview.
    private func runCamera(video: Bool? = nil) {
        let video = video ?? sending.video, audio = sending.audio && core.hasClient
        let plan = video || audio ? CameraController.Plan(lens: lens, config: config, video: video, audio: audio) : nil
        cameraNumber += 1
        let number = cameraNumber
        cameraReady = false
        camera.run(plan) { [weak self] error in
            self?.queue.async {
                guard let self, number == self.cameraNumber else { return }
                if let error {
                    self.log.error("camera: \(String(describing: error), privacy: .public)")
                    self.fallBack()
                } else if video {
                    self.cameraReady = true
                    self.encoder?.requestKeyframe()
                    if self.secondsWithoutPicture != nil { self.secondsWithoutPicture = 0 }
                    self.report(.cameraFailed, false)
                }
            }
        }
    }

    /// The PC asked for another config or lens. False when that is not possible: nothing changed.
    private func change(to wanted: StreamConfig, lens id: String) -> Bool {
        defer { sendConfig() }   // also after a refusal: the PC then shows what really runs
        let sizes = sizes(of: id)
        var next: StreamConfig? = wanted
        if id != lens {
            next = wanted.fitTo(sizes)   // another lens may have other sizes
        } else if let problem = wanted.problem(sizes: sizes) {
            log.info("can't stream \(problem, privacy: .public)")
            next = nil
        }
        guard let next else { return false }
        guard next != config || id != lens else { return true }
        fallback.newEpisode()
        (config, lens) = (next, id)
        restart()
        return true
    }

    private func restart() {
        guard running else { return }
        runCamera()
        if core.hasClient, sending.video { startEncoder() }
    }

    /// The present config gives no video: try the next one.
    private func fallBack() {
        guard running else { return }
        if let next = fallback.failed(config, sizes: sizes(of: lens)) {
            log.notice("no video at \(self.config.width)x\(self.config.height) at \(self.config.fps) fps, trying \(next.width)x\(next.height) at \(next.fps) fps")
            config = next
            sendConfig()
            restart()
        } else {
            stopEncoder()
            runCamera(video: false)   // do not leave the camera on
            report(.cameraFailed, true)
        }
    }

    private func sizes(of id: String) -> [String: [SizeCap]] {
        camera.lenses.first { $0.id == id }?.sizes ?? [:]
    }

    private func send(_ keyframe: Bool, _ ptsUs: Int64, _ data: Data, from number: Int) {
        guard encoder != nil, number == encoderNumber else { return }   // a frame of the previous encoder
        core.sendVideo(keyframe: keyframe, ptsUs: ptsUs, data)
        if secondsWithoutPicture != nil {
            secondsWithoutPicture = nil
            log.notice("first frame out")
            fallback.succeeded(config)
        }
        sentFrames += 1
        sentBytes += data.count
    }

    private func send(_ ptsUs: Int64, _ pcm: Data) {
        guard core.hasClient, sending.audio else { return }
        for chunk in chunker.add(pcm, ptsUs: ptsUs) { core.sendAudio(ptsUs: chunk.ptsUs, chunk.pcm) }
    }

    private var lastRates = (fps: 0.0, kbps: 0)

    private func sendStatus(measured: Bool) {
        if measured {
            if encoder == nil, cameraReady, sending.video, core.hasClient { startEncoder(again: true) }
            if let seconds = secondsWithoutPicture, cameraReady, !interrupted {
                secondsWithoutPicture = seconds + 1
                if seconds >= Self.patience { fallBack() }
            }
            let now = DispatchTime.now()
            let seconds = Double(now.uptimeNanoseconds - countedSince.uptimeNanoseconds) / 1e9
            if seconds > 0.5 {
                lastRates = ((Double(sentFrames) / seconds * 10).rounded() / 10, Int(Double(sentBytes) * 8 / 1000 / seconds))
                (sentFrames, sentBytes, countedSince) = (0, 0, now)
            }
        }
        let hot = ProcessInfo.processInfo.thermalState.rawValue >= ProcessInfo.ThermalState.serious.rawValue
        core.sendStatus(Status(battery: battery.percent, charging: battery.charging, fps: lastRates.fps,
                               bitrateKbps: lastRates.kbps, hot: hot, rotation: rotation, audio: sending.audio, video: sending.video).json())
    }
}

extension StreamEngine: ServerDelegate {
    func hello() -> [String: Any] {
        helloJSON(cameras: camera.lenses, codecs: VideoEncoder.codecs)
    }

    func clientReady() {
        state.live = true
        chunker = PcmChunker()   // not muted
        fallback.newEpisode()
        // As on Android, a new PC starts with the first lens and default settings; the size stays.
        if let first = camera.lenses.first {
            controls.reset(to: first)
            if lens != first.id {
                _ = change(to: config, lens: first.id)
            } else if !cameraReady || sending.audio {
                runCamera()   // it failed for the last PC, or the microphone joins
            }
        }
        if let encoder {
            encoder.requestKeyframe()
        } else if sending.video {
            startEncoder()
        }
        sendStatus(measured: false)   // at once, so the picture is upright from the first frame
    }

    func clientGone() {
        state.live = false
        stopEncoder()
        controls.torchOff()
        if sending.audio { runCamera() }   // the microphone leaves
    }

    func keyframeNeeded() {
        encoder?.requestKeyframe()
    }

    func control(_ message: [String: Any]) {
        switch message["cmd"] as? String {
        case "keyframe":
            encoder?.requestKeyframe()
        case "mic":
            guard let on = message["on"] as? Bool else { return }
            chunker.muted = !on
            if on, !sending.audio { DispatchQueue.main.async { self.onMicWanted() } }
        default:
            controls.handle(message)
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
