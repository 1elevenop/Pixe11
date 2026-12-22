import Foundation

/// HELLO. `ois` is always false: Apple's stabilization is one switch, sent as `eis`.
public func helloJSON(cameras: [CameraCaps], codecs: [String]) -> [String: Any] {
    func list(_ sizes: [SizeCap]) -> [[Int]] { sizes.map { [$0.width, $0.height, $0.maxFps] } }
    func range<T: BinaryInteger>(_ range: ClosedRange<T>?) -> Any { range.map { [$0.lowerBound, $0.upperBound] } ?? NSNull() }
    let cameras = cameras.map { camera -> [String: Any] in
        // Every size some codec can do, at the best speed any of them reaches, the largest first.
        var best: [[Int]: Int] = [:]
        for size in camera.sizes.values.joined() {
            best[[size.width, size.height]] = max(best[[size.width, size.height]] ?? 0, size.maxFps)
        }
        let sizes = best.map { $0.key + [$0.value] }.sorted { $0[0] * $0[1] > $1[0] * $1[1] }
        return ["id": camera.id, "facing": camera.facing, "label": camera.label,
                "sizes": sizes, "codec_sizes": camera.sizes.mapValues(list),
                "zoom": [camera.zoom.lowerBound, camera.zoom.upperBound], "torch": camera.torch,
                "ois": false, "eis": camera.stabilization, "iso": range(camera.iso), "shutter_ns": range(camera.shutterNs),
                "focus_min_diopters": camera.focusMinDiopters ?? NSNull(), "ev": range(camera.ev),
                "ev_step": camera.ev == 0...0 ? 0.0 : 1.0 / 3, "manual_wb": camera.manualWb]
    }
    return ["cameras": cameras, "codecs": codecs]
}

/// STATUS, once a second. There is no `temp_c`: iOS does not tell apps the temperature.
public struct Status {
    public var battery: Int, charging: Bool, fps: Double, bitrateKbps: Int, hot: Bool
    /// Degrees clockwise the PC must turn the picture; nil until known.
    public var rotation: Int?
    public var audio: Bool, video: Bool

    public init(battery: Int, charging: Bool, fps: Double, bitrateKbps: Int, hot: Bool,
                rotation: Int?, audio: Bool, video: Bool) {
        self.battery = battery
        self.charging = charging
        self.fps = fps
        self.bitrateKbps = bitrateKbps
        self.hot = hot
        self.rotation = rotation
        self.audio = audio
        self.video = video
    }

    public func json() -> [String: Any] {
        var out: [String: Any] = ["battery": battery, "charging": charging, "fps": fps, "bitrate_kbps": bitrateKbps]
        if hot { out["hot"] = true }
        if let rotation, [0, 90, 180, 270].contains(rotation) { out["rotation"] = rotation }
        if !audio { out["audio"] = false }
        if !video { out["video"] = false }
        return out
    }
}
