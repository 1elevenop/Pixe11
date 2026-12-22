import AVFoundation
import PhoneCamKit

extension AVCaptureDevice {
    /// Puts the settings on this lens. Only what differs from `old` is touched; nil means everything,
    /// for a lens or format that was just opened.
    func apply(_ s: CameraSettings, instead old: CameraSettings?, lastAuto: inout (iso: Float, duration: CMTime)?,
               fps: Int, caps: CameraCaps) throws {
        try lockForConfiguration()
        defer { unlockForConfiguration() }
        if old?.zoom != s.zoom {
            videoZoomFactor = min(max(CGFloat(s.zoom), minAvailableVideoZoomFactor), min(maxAvailableVideoZoomFactor, activeFormat.videoMaxZoomFactor))
        }
        if old?.torch != s.torch, hasTorch, isTorchModeSupported(s.torch ? .on : .off) {
            torchMode = s.torch ? .on : .off
        }
        if old?.focusDiopters != s.focusDiopters || old?.focusTap != s.focusTap || old?.focusPoint != s.focusPoint || old?.afLock != s.afLock {
            focus(s, tapped: old?.focusTap != s.focusTap)
        }
        if old?.iso != s.iso || old?.shutterNs != s.shutterNs || old?.aeLock != s.aeLock || old?.focusPoint != s.focusPoint {
            expose(s, lastAuto: &lastAuto, fps: fps, caps: caps)
        }
        if old?.ev != s.ev {
            let bias = min(max(Float(s.ev) / 3, minExposureTargetBias), maxExposureTargetBias)
            setExposureTargetBias(bias, completionHandler: nil)
        }
        if old?.wb != s.wb || old?.kelvin != s.kelvin { whiteBalance(s) }
    }

    private func focus(_ s: CameraSettings, tapped: Bool) {
        if let diopters = s.focusDiopters, isLockingFocusWithCustomLensPositionSupported {
            let near = minimumFocusDistance > 0 ? 1000 / Double(minimumFocusDistance) : 0
            setFocusModeLocked(lensPosition: Float(lensPosition(diopters: diopters, minDiopters: near)), completionHandler: nil)
        } else if let point = s.focusPoint, tapped, isFocusPointOfInterestSupported, isFocusModeSupported(.autoFocus) {
            focusPointOfInterest = CGPoint(x: point.x, y: point.y)
            focusMode = .autoFocus   // focuses once, then holds
        } else if s.afLock {
            if isFocusModeSupported(.locked) { focusMode = .locked }
        } else if s.focusPoint == nil, isFocusModeSupported(.continuousAutoFocus) {
            if isFocusPointOfInterestSupported { focusPointOfInterest = CGPoint(x: 0.5, y: 0.5) }
            focusMode = .continuousAutoFocus
        }
    }

    private func expose(_ s: CameraSettings, lastAuto: inout (iso: Float, duration: CMTime)?, fps: Int, caps: CameraCaps) {
        if exposureMode != .custom { lastAuto = (iso, exposureDuration) }
        let last = lastAuto ?? (iso, exposureDuration)
        if let manual = manualExposure(s, lastIso: Int(last.iso), lastShutterNs: Int64(last.duration.seconds * 1e9), fps: fps, caps: caps),
           isExposureModeSupported(.custom) {
            // This format's own limits may be narrower than those of the usual one.
            let duration = CMTimeClampToRange(CMTime(value: manual.shutterNs, timescale: 1_000_000_000),
                                              range: CMTimeRange(start: activeFormat.minExposureDuration, end: activeFormat.maxExposureDuration))
            setExposureModeCustom(duration: duration, iso: min(max(Float(manual.iso), activeFormat.minISO), activeFormat.maxISO),
                                  completionHandler: nil)
        } else if s.aeLock {
            if isExposureModeSupported(.locked) { exposureMode = .locked }
        } else if isExposureModeSupported(.continuousAutoExposure) {
            if isExposurePointOfInterestSupported {
                exposurePointOfInterest = s.focusPoint.map { CGPoint(x: $0.x, y: $0.y) } ?? CGPoint(x: 0.5, y: 0.5)
            }
            exposureMode = .continuousAutoExposure
        }
    }

    private func whiteBalance(_ s: CameraSettings) {
        if let kelvin = s.kelvin ?? presetKelvin(s.wb), isLockingWhiteBalanceWithCustomDeviceGainsSupported {
            var gains = deviceWhiteBalanceGains(for: WhiteBalanceTemperatureAndTintValues(temperature: Float(kelvin), tint: 0))
            func limited(_ gain: Float) -> Float { min(max(gain, 1), maxWhiteBalanceGain) }
            gains.redGain = limited(gains.redGain)
            gains.greenGain = limited(gains.greenGain)
            gains.blueGain = limited(gains.blueGain)
            setWhiteBalanceModeLocked(with: gains, completionHandler: nil)
        } else if isWhiteBalanceModeSupported(.continuousAutoWhiteBalance) {
            whiteBalanceMode = .continuousAutoWhiteBalance
        }
    }
}
