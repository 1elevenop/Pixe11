import AVFoundation
import PhoneCamKit

/// The iPhone's lenses, as HELLO describes them.
enum LensList {
    struct Lens {
        let device: AVCaptureDevice
        let caps: CameraCaps
    }

    /// The back wide lens first: it is the default.
    static func find() -> [Lens] {
        let back = AVCaptureDevice.DiscoverySession(
            deviceTypes: [.builtInWideAngleCamera, .builtInUltraWideCamera, .builtInTelephotoCamera],
            mediaType: .video, position: .back).devices
        let front = AVCaptureDevice.DiscoverySession(deviceTypes: [.builtInWideAngleCamera], mediaType: .video, position: .front).devices
        let order: [AVCaptureDevice.DeviceType] = [.builtInWideAngleCamera, .builtInUltraWideCamera, .builtInTelephotoCamera]
        let sorted = back.sorted { order.firstIndex(of: $0.deviceType) ?? 9 < order.firstIndex(of: $1.deviceType) ?? 9 } + front
        let wide = back.first { $0.deviceType == .builtInWideAngleCamera }.flatMap(usual)?.videoFieldOfView ?? 0
        return sorted.compactMap { device in describe(device, wideFieldOfView: Double(wide)).map { Lens(device: device, caps: $0) } }
    }

    /// The plainest 8-bit format of this size and speed: not binned, then the lowest top speed.
    static func format(of device: AVCaptureDevice, width: Int, height: Int, fps: Int) -> AVCaptureDevice.Format? {
        func topSpeed(_ format: AVCaptureDevice.Format) -> Double {
            format.videoSupportedFrameRateRanges.map(\.maxFrameRate).max() ?? 0
        }
        return device.formats.filter { format in
            let size = CMVideoFormatDescriptionGetDimensions(format.formatDescription)
            return size.width == width && size.height == height
                && CMFormatDescriptionGetMediaSubType(format.formatDescription) == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                && format.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= Double(fps) && $0.maxFrameRate >= Double(fps) }
        }.min { a, b in
            a.isVideoBinned != b.isVideoBinned ? !a.isVideoBinned : topSpeed(a) < topSpeed(b)
        }
    }

    /// H.264 is offered up to 4K at 30 fps; 4K at 60 needs HEVC.
    static func perCodec(_ sizes: [SizeCap]) -> [String: [SizeCap]] {
        var out = ["h264": sizes.map { $0.height > 1080 ? SizeCap(width: $0.width, height: $0.height, maxFps: min(30, $0.maxFps)) : $0 }]
        if VideoEncoder.codecs.contains("hevc") { out["hevc"] = sizes }
        return out
    }

    /// The format most streams use; its limits are those the PC shows.
    private static func usual(_ device: AVCaptureDevice) -> AVCaptureDevice.Format? {
        format(of: device, width: 1920, height: 1080, fps: 30) ?? format(of: device, width: 1280, height: 720, fps: 30)
    }

    private static func describe(_ device: AVCaptureDevice, wideFieldOfView: Double) -> CameraCaps? {
        guard let usual = usual(device) else { return nil }
        let sizes = [(3840, 2160), (1920, 1080), (1280, 720)].compactMap { size -> SizeCap? in
            guard let fps = [60, 30].first(where: { format(of: device, width: size.0, height: size.1, fps: $0) != nil }) else { return nil }
            return SizeCap(width: size.0, height: size.1, maxFps: fps)
        }
        let facing = device.position == .front ? "front" : "back"
        var caps = CameraCaps(
            id: device.uniqueID, facing: facing,
            label: lensLabel(facing: facing, fieldOfView: Double(usual.videoFieldOfView), wideFieldOfView: wideFieldOfView),
            sizes: perCodec(sizes))
        caps.zoom = 1...max(1, min(10, Double(usual.videoMaxZoomFactor)))
        caps.torch = device.hasTorch && device.isTorchModeSupported(.on)
        caps.stabilization = usual.isVideoStabilizationModeSupported(.standard)
        caps.manualWb = device.isLockingWhiteBalanceWithCustomDeviceGainsSupported
        caps.focusPoint = device.isFocusPointOfInterestSupported && device.isFocusModeSupported(.autoFocus)
        if device.isExposureModeSupported(.custom) {
            caps.iso = Int(usual.minISO.rounded(.up))...max(Int(usual.minISO.rounded(.up)), Int(usual.maxISO))
            let shortest = Int64((usual.minExposureDuration.seconds * 1e9).rounded(.up))
            let longest = min(33_333_333, Int64(usual.maxExposureDuration.seconds * 1e9))   // one frame at 30 fps
            caps.shutterNs = min(shortest, longest)...longest
        }
        // Apple gives the nearest distance in mm, or -1 when it does not know.
        if device.isLockingFocusWithCustomLensPositionSupported, device.minimumFocusDistance > 0 {
            caps.focusMinDiopters = 1000 / Double(device.minimumFocusDistance)
        }
        let steps = Int(min(3, max(0, min(-device.minExposureTargetBias, device.maxExposureTargetBias))) * 3)
        caps.ev = -steps...steps
        return caps
    }
}
