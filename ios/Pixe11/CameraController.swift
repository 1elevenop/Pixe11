import AVFoundation
import PhoneCamKit
import os

/// The lenses and the microphone: raw frames for the encoder, sound for the PC, and the session for the
/// preview. `run` says what is wanted; the last call wins, so a late start can never undo a stop.
///
/// Sendable by hand: the session is set up and run on its own queue. Set the callbacks before `run`.
final class CameraController: NSObject, @unchecked Sendable {
    enum Failure: Error { case noLens, noFormat, refused }

    /// What runs: the camera only with `video`, the microphone only with `audio`.
    struct Plan: Equatable {
        var lens: String
        var config: StreamConfig
        var video, audio: Bool
    }

    let session = AVCaptureSession()
    /// On the capture queue, timed by the host clock.
    var onFrame: (CVPixelBuffer, CMTime) -> Void = { _, _ in }
    /// s16le mono 48 kHz, on the sound queue, timed by the host clock.
    var onSound: (_ ptsUs: Int64, _ pcm: Data) -> Void = { _, _ in }
    /// Degrees clockwise that make the picture upright: 0, 90, 180 or 270. On the main queue.
    var onRotation: (Int) -> Void = { _ in }
    /// A call or another app took the camera or the microphone, or (empty) they are back. On the main queue.
    var onInterrupted: (Set<Problem>) -> Void = { _ in }

    private let videoOutput = AVCaptureVideoDataOutput()
    private let audioOutput = AVCaptureAudioDataOutput()
    private let microphone = Microphone()
    private let sessionQueue = DispatchQueue(label: "pixe11.camera.session")
    private let frameQueue = DispatchQueue(label: "pixe11.camera.frames", qos: .userInteractive)
    private let soundQueue = DispatchQueue(label: "pixe11.camera.sound", qos: .userInteractive)
    private let log = Logger(subsystem: "pixe11", category: "camera")
    // Only on the session queue:
    private var plan: Plan?
    private var settings = CameraSettings()
    private var applied: CameraSettings?
    private var lastAuto: (iso: Float, duration: CMTime)?
    private var videoInput: AVCaptureDeviceInput?
    private var audioInput: AVCaptureDeviceInput?
    private var runningConfig: StreamConfig?
    // Only on the main queue:
    private weak var previewLayer: AVCaptureVideoPreviewLayer?
    private var rotatedDevice: AVCaptureDevice?
    private var rotations: [AVCaptureDevice.RotationCoordinator] = []
    private var observations: [NSKeyValueObservation] = []

    #if targetEnvironment(simulator)
    private let testPicture = SimulatorCamera()
    /// Two test pictures that can do everything.
    let lenses: [CameraCaps] = [("simulator", "back", "Test picture"), ("simulator-front", "front", "Front test picture")].map {
        let all = [(3840, 2160), (1920, 1080), (1280, 720)].map { SizeCap(width: $0.0, height: $0.1, maxFps: 60) }
        return CameraCaps(id: $0.0, facing: $0.1, label: $0.2, sizes: LensList.perCodec(all), zoom: 1...8, torch: true,
                          stabilization: true, manualWb: true, focusPoint: true, iso: 50...3200,
                          shutterNs: 100_000...33_333_333, focusMinDiopters: 10, ev: -9...9)
    }
    #else
    private let devices = LensList.find()
    /// The default first.
    var lenses: [CameraCaps] { devices.map(\.caps) }
    #endif

    override init() {
        super.init()
        session.automaticallyConfiguresCaptureDeviceForWideColor = false
        videoOutput.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        videoOutput.alwaysDiscardsLateVideoFrames = true
        videoOutput.setSampleBufferDelegate(self, queue: frameQueue)
        audioOutput.setSampleBufferDelegate(self, queue: soundQueue)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(interrupted), name: AVCaptureSession.wasInterruptedNotification, object: session)
        center.addObserver(self, selector: #selector(interruptionEnded), name: AVCaptureSession.interruptionEndedNotification, object: session)
        center.addObserver(self, selector: #selector(failed), name: AVCaptureSession.runtimeErrorNotification, object: session)
    }

    /// Nil stops everything. `done` gets the reason when the plan can't run. Needs the permissions first.
    func run(_ plan: Plan?, done: @escaping (Error?) -> Void = { _ in }) {
        sessionQueue.async { [self] in
            self.plan = plan
            #if targetEnvironment(simulator)
            testPicture.run(plan, frame: { [weak self] in self?.onFrame($0, $1) }, sound: { [weak self] in self?.onSound($0, $1) })
            DispatchQueue.main.async { self.onRotation(0) }
            done(nil)
            #else
            guard let plan else {
                session.stopRunning()
                applied = nil   // iOS puts the torch out
                done(nil)
                return
            }
            do {
                try configure(plan)
                if !session.isRunning { session.startRunning() }
                applySettings()
                done(nil)
            } catch {
                done(error)
            }
            #endif
        }
    }

    /// Kept, and used again after each change of lens or size.
    func apply(_ settings: CameraSettings) {
        sessionQueue.async { [self] in
            self.settings = settings
            log.notice("settings \(String(describing: settings), privacy: .public)")
            applySettings()
        }
    }

    /// Keeps the preview upright. Call on the main queue.
    func attach(_ layer: AVCaptureVideoPreviewLayer) {
        layer.session = session
        previewLayer = layer
        observeRotation()
    }

    // MARK: setup (session queue)

    #if targetEnvironment(simulator)
    private func applySettings() {}
    #else
    private func applySettings() {
        guard let device = videoInput?.device, session.isRunning, let plan, plan.video,
              let caps = lenses.first(where: { $0.id == plan.lens }) else { return }
        do {
            try device.apply(settings, instead: applied, lastAuto: &lastAuto, fps: plan.config.fps, caps: caps)
            applied = settings
        } catch {
            log.error("settings refused: \(String(describing: error), privacy: .public)")
        }
        if let connection = videoOutput.connection(with: .video), connection.isVideoStabilizationSupported {
            let mode: AVCaptureVideoStabilizationMode = settings.stabilization ? .standard : .off
            if connection.preferredVideoStabilizationMode != mode { connection.preferredVideoStabilizationMode = mode }
        }
    }

    private func configure(_ plan: Plan) throws {
        let lens = plan.video ? devices.first { $0.caps.id == plan.lens }?.device : nil
        if plan.video, lens == nil { throw Failure.noLens }
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        setMicrophone(plan.audio)

        if videoInput?.device != lens {
            if let videoInput { session.removeInput(videoInput) }
            videoInput = nil
            runningConfig = nil
        }
        guard let lens else {
            if session.outputs.contains(videoOutput) { session.removeOutput(videoOutput) }
            return
        }
        if session.canSetSessionPreset(.inputPriority) { session.sessionPreset = .inputPriority }   // keep the format chosen below
        if videoInput == nil {
            let input = try AVCaptureDeviceInput(device: lens)
            guard session.canAddInput(input) else { throw Failure.refused }
            session.addInput(input)
            videoInput = input
            DispatchQueue.main.async { [self] in
                rotatedDevice = lens
                observeRotation()
            }
        }
        if !session.outputs.contains(videoOutput) {
            guard session.canAddOutput(videoOutput) else { throw Failure.refused }
            session.addOutput(videoOutput)
        }
        if runningConfig?.width != plan.config.width || runningConfig?.height != plan.config.height || runningConfig?.fps != plan.config.fps {
            try setFormat(lens, plan.config)
            applied = nil   // a new format starts with its own settings
        }
        runningConfig = plan.config
        // The stream stays the sensor's own image; STATUS tells the PC how to turn it.
        if let connection = videoOutput.connection(with: .video), connection.isVideoRotationAngleSupported(0) {
            connection.videoRotationAngle = 0
        }
    }

    /// A microphone that can't be used leaves the picture alone.
    private func setMicrophone(_ on: Bool) {
        if !on {
            if let audioInput { session.removeInput(audioInput) }
            audioInput = nil
            if session.outputs.contains(audioOutput) { session.removeOutput(audioOutput) }
        } else if audioInput == nil {
            guard let device = AVCaptureDevice.default(for: .audio), let input = try? AVCaptureDeviceInput(device: device),
                  session.canAddInput(input) else {
                log.error("no microphone")
                return
            }
            session.addInput(input)
            audioInput = input
            if session.canAddOutput(audioOutput) { session.addOutput(audioOutput) }
        }
    }

    private func setFormat(_ device: AVCaptureDevice, _ config: StreamConfig) throws {
        guard let format = LensList.format(of: device, width: config.width, height: config.height, fps: config.fps) else {
            throw Failure.noFormat
        }
        try device.lockForConfiguration()
        defer { device.unlockForConfiguration() }
        device.activeFormat = format
        device.activeVideoMinFrameDuration = CMTime(value: 1, timescale: CMTimeScale(config.fps))
        device.activeVideoMaxFrameDuration = CMTime(value: 1, timescale: CMTimeScale(config.fps))
        if format.isVideoHDRSupported {
            device.automaticallyAdjustsVideoHDREnabled = false
            device.isVideoHDREnabled = false
        }
        if format.supportedColorSpaces.contains(.sRGB) { device.activeColorSpace = .sRGB }
    }
    #endif

    // MARK: rotation (main queue)

    /// For the lens in use, and the preview when there is one.
    private func observeRotation() {
        guard let device = rotatedDevice else { return }
        let capture = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: nil)
        rotations = [capture]
        observations = [capture.observe(\.videoRotationAngleForHorizonLevelCapture, options: [.initial, .new]) { [weak self] coordinator, _ in
            let quadrant = (Int((coordinator.videoRotationAngleForHorizonLevelCapture / 90).rounded()) * 90) % 360
            DispatchQueue.main.async { self?.onRotation(quadrant) }
        }]
        guard let layer = previewLayer else { return }
        let preview = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: layer)
        rotations.append(preview)
        observations.append(preview.observe(\.videoRotationAngleForHorizonLevelPreview, options: [.initial, .new]) { [weak layer] coordinator, _ in
            let angle = coordinator.videoRotationAngleForHorizonLevelPreview
            DispatchQueue.main.async {
                guard let connection = layer?.connection, connection.isVideoRotationAngleSupported(angle) else { return }
                connection.videoRotationAngle = angle
            }
        })
    }

    // MARK: notifications

    @objc private func interrupted(_ note: Notification) {
        log.notice("interrupted: \(String(describing: note.userInfo), privacy: .public)")
        let code = note.userInfo?[AVCaptureSessionInterruptionReasonKey] as? Int
        let takesSound = code == AVCaptureSession.InterruptionReason.audioDeviceInUseByAnotherClient.rawValue
        sessionQueue.async { [self] in
            // iOS pauses the whole session, so a call that takes the microphone also stops the picture.
            var paused: Set<Problem> = takesSound ? [.micInterrupted] : []
            if plan?.video == true { paused.insert(.cameraInterrupted) }
            DispatchQueue.main.async { self.onInterrupted(paused) }
        }
    }

    @objc private func interruptionEnded(_ note: Notification) {
        log.notice("interruption ended")
        DispatchQueue.main.async { self.onInterrupted([]) }
        sessionQueue.async { [self] in
            applied = nil   // the PC may have changed something meanwhile, and iOS put the torch out
            applySettings()
        }
    }

    @objc private func failed(_ note: Notification) {
        log.error("camera session failed: \(String(describing: note.userInfo), privacy: .public)")
        sessionQueue.asyncAfter(deadline: .now() + 1) { [self] in
            guard plan != nil, !session.inputs.isEmpty, !session.isRunning else { return }
            session.startRunning()
            applied = nil
            applySettings()
        }
    }
}

extension CameraController: AVCaptureVideoDataOutputSampleBufferDelegate, AVCaptureAudioDataOutputSampleBufferDelegate {
    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        // The session's clock changes when the microphone comes or goes; the host clock does not.
        var time = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
        if let clock = session.synchronizationClock {
            time = CMSyncConvertTime(time, from: clock, to: CMClockGetHostTimeClock())
        }
        if output === audioOutput {
            if let pcm = microphone.convert(sampleBuffer) { onSound(Int64((time.seconds * 1_000_000).rounded()), pcm) }
        } else if let image = CMSampleBufferGetImageBuffer(sampleBuffer) {
            onFrame(image, time)
        }
    }
}
