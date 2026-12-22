import Foundation

/// One lens, as HELLO describes it. A missing range means the control is not available.
public struct CameraCaps {
    public var id, facing, label: String
    /// What each codec can stream.
    public var sizes: [String: [SizeCap]]
    /// 1...1 when fixed.
    public var zoom: ClosedRange<Double>
    public var torch, stabilization, manualWb, focusPoint: Bool
    public var iso: ClosedRange<Int>?
    public var shutterNs: ClosedRange<Int64>?
    /// The nearest manual focus distance; far is 0.
    public var focusMinDiopters: Double?
    /// In steps of 1/3 EV; 0...0 when not available.
    public var ev: ClosedRange<Int>

    public init(id: String, facing: String, label: String, sizes: [String: [SizeCap]], zoom: ClosedRange<Double> = 1...1,
                torch: Bool = false, stabilization: Bool = false, manualWb: Bool = false, focusPoint: Bool = false,
                iso: ClosedRange<Int>? = nil, shutterNs: ClosedRange<Int64>? = nil, focusMinDiopters: Double? = nil,
                ev: ClosedRange<Int> = 0...0) {
        self.id = id
        self.facing = facing
        self.label = label
        self.sizes = sizes
        self.zoom = zoom
        self.torch = torch
        self.stabilization = stabilization
        self.manualWb = manualWb
        self.focusPoint = focusPoint
        self.iso = iso
        self.shutterNs = shutterNs
        self.focusMinDiopters = focusMinDiopters
        self.ev = ev
    }
}

/// A place in the stream's picture, 0...1 from its top left corner.
public struct FocusPoint: Equatable {
    public let x, y: Double

    public init(x: Double, y: Double) {
        self.x = x
        self.y = y
    }
}

/// What the user set on the PC, already clamped to the lens. The defaults are those of a new session.
public struct CameraSettings: Equatable {
    public var zoom = 1.0, torch = false, afLock = false, aeLock = false
    public var focusPoint: FocusPoint?
    /// Goes up at each tap, so a second tap at the same place focuses again.
    public var focusTap = 0
    public var ev = 0
    /// auto, daylight, cloudy, incandescent, fluorescent or manual; `kelvin` only with manual.
    public var wb = "auto", kelvin: Int?
    /// Nil: automatic.
    public var iso: Int?, shutterNs: Int64?, focusDiopters: Double?
    public var stabilization = false

    public init() {}
}

/// Turns CONTROL commands into camera settings and stream restarts, with the Android app's rules
/// (ControlHandler.kt). A command the lens can't do, or with a bad value, is ignored.
public final class ControlHandler {
    public private(set) var caps: CameraCaps
    public private(set) var settings = CameraSettings()

    private let lookup: (String) -> CameraCaps?
    private let config: () -> StreamConfig
    private let onSettings: (CameraSettings) -> Void
    private let restart: (StreamConfig, String) -> Bool

    /// - onSettings: called only when a setting really changed, and at each reset or lens switch.
    /// - restart: stream this config from this lens; false when refused and nothing changed.
    public init(caps: CameraCaps, lookup: @escaping (String) -> CameraCaps?, config: @escaping () -> StreamConfig,
                onSettings: @escaping (CameraSettings) -> Void,
                restart: @escaping (StreamConfig, _ cameraId: String) -> Bool) {
        self.caps = caps
        self.lookup = lookup
        self.config = config
        self.onSettings = onSettings
        self.restart = restart
    }

    /// A new client: this lens with default settings. Moving the stream there is the caller's job.
    public func reset(to caps: CameraCaps) {
        self.caps = caps
        settings = CameraSettings()
        onSettings(settings)
    }

    /// The PC left, or the stream stopped: do not leave the light on.
    public func torchOff() {
        guard settings.torch else { return }
        settings.torch = false
        onSettings(settings)
    }

    /// Every command except `keyframe` and `mic`.
    public func handle(_ message: [String: Any]) {
        var s = settings
        switch message["cmd"] as? String {
        case "zoom":
            guard let ratio = number(message["ratio"]) else { return }
            s.zoom = ratio.clamped(to: caps.zoom)
        case "torch":
            guard caps.torch, let on = bool(message["on"]) else { return }
            s.torch = on
        case "focus_point":
            guard caps.focusPoint, let x = number(message["x"]), let y = number(message["y"]) else { return }
            s.focusPoint = FocusPoint(x: x.clamped(to: 0...1), y: y.clamped(to: 0...1))
            s.focusTap += 1
        case "af_lock":
            guard let on = bool(message["on"]) else { return }
            s.afLock = on
            if !on { s.focusPoint = nil }   // back to continuous autofocus
        case "ae_lock":
            guard let on = bool(message["on"]) else { return }
            s.aeLock = on
        case "exposure_comp":
            guard let index = number(message["index"]) else { return }
            s.ev = Int(index.clamped(to: Double(caps.ev.lowerBound)...Double(caps.ev.upperBound)))
        case "wb":
            guard let mode = message["mode"] as? String, whiteBalance(mode, message, &s) else { return }
        case "iso":
            guard let range = caps.iso else { return }
            if isNull(message["value"]) {
                s.iso = nil
            } else {
                guard let value = number(message["value"]) else { return }
                s.iso = Int(value.clamped(to: Double(range.lowerBound)...Double(range.upperBound)))
            }
        case "shutter":
            guard let range = caps.shutterNs else { return }
            if isNull(message["ns"]) {
                s.shutterNs = nil
            } else {
                guard let ns = number(message["ns"]) else { return }
                s.shutterNs = Int64(ns.clamped(to: Double(range.lowerBound)...Double(range.upperBound)))
            }
        case "focus_distance":
            guard let nearest = caps.focusMinDiopters else { return }
            if isNull(message["diopters"]) {
                s.focusDiopters = nil
                s.focusPoint = nil
            } else {
                guard let diopters = number(message["diopters"]) else { return }
                s.focusDiopters = diopters.clamped(to: 0...nearest)
            }
        case "stabilization":
            guard caps.stabilization, let on = bool(message["on"]) else { return }
            s.stabilization = on
        case "stream":
            _ = restart(config().merged(message), caps.id)
            return
        case "switch_camera":
            if let id = message["id"] as? String { switchCamera(id) }
            return
        default:
            return
        }
        guard s != settings else { return }
        settings = s
        onSettings(s)
    }

    private func whiteBalance(_ mode: String, _ message: [String: Any], _ s: inout CameraSettings) -> Bool {
        if mode == "auto" {
            s.kelvin = nil
        } else if mode == "manual", caps.manualWb {
            s.kelvin = Int((number(message["kelvin"]) ?? Double(s.kelvin ?? 5500)).clamped(to: 2000...10_000))
        } else if presetKelvin(mode) != nil, caps.manualWb {
            s.kelvin = nil
        } else {
            return false
        }
        s.wb = mode
        return true
    }

    private func switchCamera(_ id: String) {
        guard id != caps.id, let target = lookup(id) else { return }
        let old = (caps, settings)
        reset(to: target)   // first, so the new lens starts with its own settings
        if !restart(config(), id) {
            (caps, settings) = old
            onSettings(settings)
        }
    }
}

// MARK: values

/// JSON `true` is a number to Foundation; here it is not.
private func isBool(_ value: NSNumber) -> Bool {
    ["c", "B"].contains(String(cString: value.objCType))
}

private func number(_ value: Any?) -> Double? {
    guard let value = value as? NSNumber, !isBool(value), value.doubleValue.isFinite else { return nil }
    return value.doubleValue
}

private func bool(_ value: Any?) -> Bool? {
    guard let value = value as? NSNumber, isBool(value) else { return nil }
    return value.boolValue
}

/// Null or absent means "back to automatic".
private func isNull(_ value: Any?) -> Bool {
    value == nil || value is NSNull
}

extension Comparable {
    func clamped(to range: ClosedRange<Self>) -> Self {
        min(max(self, range.lowerBound), range.upperBound)
    }
}

/// Nil for "auto" and unknown modes.
public func presetKelvin(_ mode: String) -> Int? {
    ["daylight": 5500, "cloudy": 6500, "incandescent": 3000, "fluorescent": 4000][mode]
}

/// Apple's lens position for a focus distance: 1 is far, 0 the nearest. An approximation, as Apple
/// gives the position no unit.
public func focusPosition(diopters: Double, minDiopters: Double) -> Double {
    minDiopters > 0 ? 1 - (diopters / minDiopters).clamped(to: 0...1) : 1
}

public struct ManualExposure: Equatable {
    public let iso: Int, shutterNs: Int64

    public init(iso: Int, shutterNs: Int64) {
        self.iso = iso
        self.shutterNs = shutterNs
    }
}

/// Apple sets both values together: the one the user left automatic keeps its last automatic value.
/// Nil when both are automatic. The shutter is at most one frame long.
public func manualExposure(_ s: CameraSettings, lastIso: Int, lastShutterSeconds: Double, fps: Int, caps: CameraCaps) -> ManualExposure? {
    guard s.iso != nil || s.shutterNs != nil, let iso = caps.iso, let shutter = caps.shutterNs else { return nil }
    let frame = 1_000_000_000 / Int64(fps)
    // An unknown last shutter time becomes half a frame.
    let last = lastShutterSeconds.isFinite ? Int64((lastShutterSeconds * 1e9).rounded().clamped(to: 0...1e9)) : frame / 2
    return ManualExposure(iso: (s.iso ?? lastIso).clamped(to: iso),
                          shutterNs: min((s.shutterNs ?? last).clamped(to: shutter), frame))
}

/// "Back", "Front", "Ultrawide 0.5×" or "Tele 3×". The angles are horizontal, in degrees.
public func lensLabel(facing: String, fieldOfView: Double, wideFieldOfView: Double) -> String {
    guard facing == "back" else { return "Front" }
    func size(_ degrees: Double) -> Double { tan(degrees * .pi / 360) }
    let ratio = (size(wideFieldOfView) / size(fieldOfView) * 10).rounded() / 10
    guard ratio != 1, ratio.isFinite else { return "Back" }
    let text = ratio == ratio.rounded() ? String(Int(ratio)) : String(ratio)
    return "\(ratio < 1 ? "Ultrawide" : "Tele") \(text)×"
}
