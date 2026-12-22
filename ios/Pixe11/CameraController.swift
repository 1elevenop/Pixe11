import AVFoundation
import PhoneCamKit
import os

/// The back camera: raw 1080p30 frames for the encoder, and the session for the preview.
///
/// Sendable by hand: the session is set up and run on its own queue. Set the callbacks before `start`.
final class CameraController: NSObject, @unchecked Sendable {
    enum Failure: Error { case noCamera, noFormat }

    static let size = SizeCap(width: 1920, height: 1080, maxFps: 30)

    let session = AVCaptureSession()
    /// On the capture queue.
    var onFrame: (CVPixelBuffer, CMTime) -> Void = { _, _ in }
    /// Degrees clockwise that make the picture upright: 0, 90, 180 or 270. On the main queue.
    var onRotation: (Int) -> Void = { _ in }
    /// Another app or a call took the camera (true), or it is back (false). On the main queue.
    var onInterrupted: (Bool) -> Void = { _ in }

    private let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
    private let output = AVCaptureVideoDataOutput()
    private let sessionQueue = DispatchQueue(label: "pixe11.camera.session")
    private let frameQueue = DispatchQueue(label: "pixe11.camera.frames", qos: .userInteractive)
    private let log = Logger(subsystem: "pixe11", category: "camera")
    // Only on the session queue:
    private var configured = false
    private var wanted = false
    // Only on the main queue:
    private var captureRotation: AVCaptureDevice.RotationCoordinator?
    private var captureObservation: NSKeyValueObservation?
    private var previewRotation: AVCaptureDevice.RotationCoordinator?
    private var previewObservation: NSKeyValueObservation?

    #if targetEnvironment(simulator)
    private let testPicture = SimulatorCamera()

    var info: CameraCaps? { CameraCaps(id: "simulator", facing: "back", label: "Test picture", sizes: ["h264": [Self.size]]) }
    #else
    /// Nil without a camera.
    var info: CameraCaps? {
        device.map { CameraCaps(id: $0.uniqueID, facing: "back", label: "Back", sizes: ["h264": [Self.size]]) }
    }
    #endif

    override init() {
        super.init()
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(interrupted), name: AVCaptureSession.wasInterruptedNotification, object: session)
        center.addObserver(self, selector: #selector(interruptionEnded), name: AVCaptureSession.interruptionEndedNotification, object: session)
        center.addObserver(self, selector: #selector(failed), name: AVCaptureSession.runtimeErrorNotification, object: session)
    }

    /// Needs the camera permission first.
    func start() async throws {
        #if targetEnvironment(simulator)
        testPicture.start(on: frameQueue) { [weak self] in self?.onFrame($0, $1) }
        await MainActor.run { onRotation(0) }
        #else
        try await withCheckedThrowingContinuation { (done: CheckedContinuation<Void, Error>) in
            sessionQueue.async { [self] in
                do {
                    if !configured { try configure() }
                    wanted = true
                    session.startRunning()
                    done.resume()
                } catch {
                    done.resume(throwing: error)
                }
            }
        }
        await MainActor.run { observeRotation() }
        #endif
    }

    func stop() {
        #if targetEnvironment(simulator)
        testPicture.stop()
        #endif
        sessionQueue.async { [self] in
            wanted = false
            session.stopRunning()
        }
    }

    /// Keeps the preview upright. Call on the main queue.
    func attach(_ layer: AVCaptureVideoPreviewLayer) {
        layer.session = session
        guard let device else { return }
        let coordinator = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: layer)
        previewRotation = coordinator
        previewObservation = coordinator.observe(\.videoRotationAngleForHorizonLevelPreview, options: [.initial, .new]) { [weak layer] coordinator, _ in
            let angle = coordinator.videoRotationAngleForHorizonLevelPreview
            DispatchQueue.main.async {
                guard let connection = layer?.connection, connection.isVideoRotationAngleSupported(angle) else { return }
                connection.videoRotationAngle = angle
            }
        }
    }

    // MARK: setup (session queue)

    private func configure() throws {
        guard let device else { throw Failure.noCamera }
        let input = try AVCaptureDeviceInput(device: device)
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .inputPriority   // keep the format chosen below
        session.automaticallyConfiguresCaptureDeviceForWideColor = false
        session.inputs.forEach(session.removeInput)
        session.outputs.forEach(session.removeOutput)

        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: frameQueue)
        guard session.canAddInput(input) else { throw Failure.noCamera }
        session.addInput(input)
        guard session.canAddOutput(output) else { throw Failure.noFormat }
        session.addOutput(output)

        guard let format = Self.format(of: device) else { throw Failure.noFormat }
        try device.lockForConfiguration()
        defer { device.unlockForConfiguration() }
        device.activeFormat = format
        device.activeVideoMinFrameDuration = CMTime(value: 1, timescale: 30)
        device.activeVideoMaxFrameDuration = CMTime(value: 1, timescale: 30)
        if format.isVideoHDRSupported {
            device.automaticallyAdjustsVideoHDREnabled = false
            device.isVideoHDREnabled = false
        }
        if format.supportedColorSpaces.contains(.sRGB) { device.activeColorSpace = .sRGB }

        if let connection = output.connection(with: .video) {
            // The stream stays the sensor's own image; STATUS tells the PC how to turn it.
            if connection.isVideoRotationAngleSupported(0) { connection.videoRotationAngle = 0 }
            if connection.isVideoStabilizationSupported { connection.preferredVideoStabilizationMode = .off }
        }
        configured = true
    }

    /// The plainest 8-bit 1080p format that can do 30 fps: not binned, then the lowest top speed.
    private static func format(of device: AVCaptureDevice) -> AVCaptureDevice.Format? {
        func topSpeed(_ format: AVCaptureDevice.Format) -> Double {
            format.videoSupportedFrameRateRanges.map(\.maxFrameRate).max() ?? 0
        }
        return device.formats.filter { format in
            let size = CMVideoFormatDescriptionGetDimensions(format.formatDescription)
            return size.width == Self.size.width && size.height == Self.size.height
                && CMFormatDescriptionGetMediaSubType(format.formatDescription) == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                && format.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= 30 && $0.maxFrameRate >= 30 }
        }.min { a, b in
            a.isVideoBinned != b.isVideoBinned ? !a.isVideoBinned : topSpeed(a) < topSpeed(b)
        }
    }

    // MARK: rotation (main queue)

    private func observeRotation() {
        guard captureRotation == nil, let device else { return }
        let coordinator = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: nil)
        captureRotation = coordinator
        captureObservation = coordinator.observe(\.videoRotationAngleForHorizonLevelCapture, options: [.initial, .new]) { [weak self] coordinator, _ in
            let quadrant = (Int((coordinator.videoRotationAngleForHorizonLevelCapture / 90).rounded()) * 90) % 360
            DispatchQueue.main.async { self?.onRotation(quadrant) }
        }
    }

    // MARK: notifications

    @objc private func interrupted(_ note: Notification) {
        log.info("camera interrupted: \(String(describing: note.userInfo), privacy: .public)")
        DispatchQueue.main.async { self.onInterrupted(true) }
    }

    @objc private func interruptionEnded(_ note: Notification) {
        DispatchQueue.main.async { self.onInterrupted(false) }
    }

    @objc private func failed(_ note: Notification) {
        log.error("camera session failed: \(String(describing: note.userInfo), privacy: .public)")
        sessionQueue.asyncAfter(deadline: .now() + 1) { [self] in
            if wanted, !session.isRunning { session.startRunning() }
        }
    }
}

extension CameraController: AVCaptureVideoDataOutputSampleBufferDelegate {
    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let image = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        onFrame(image, CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
    }
}
