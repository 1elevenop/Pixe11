import Foundation

/// One picture size and the highest frame rate it can stream at.
public struct SizeCap: Equatable {
    public let width, height, maxFps: Int

    public init(width: Int, height: Int, maxFps: Int) {
        self.width = width
        self.height = height
        self.maxFps = maxFps
    }
}

/// What the phone streams (CONFIG).
public struct StreamConfig: Equatable {
    public var width = 1920, height = 1080, fps = 30, bitrateKbps = 16000, codec = "h264"

    public init(width: Int = 1920, height: Int = 1080, fps: Int = 30, bitrateKbps: Int = 16000, codec: String = "h264") {
        self.width = width
        self.height = height
        self.fps = fps
        self.bitrateKbps = bitrateKbps
        self.codec = codec
    }

    public func json(camera: String) -> [String: Any] {
        ["codec": codec, "width": width, "height": height, "fps": fps, "bitrate_kbps": bitrateKbps, "camera": camera]
    }

    /// This config with the values of a `stream` command; missing or mistyped ones stay as they are.
    public func merged(_ control: [String: Any]) -> StreamConfig {
        StreamConfig(width: control["width"] as? Int ?? width,
                     height: control["height"] as? Int ?? height,
                     fps: control["fps"] as? Int ?? fps,
                     bitrateKbps: control["bitrate_kbps"] as? Int ?? bitrateKbps,
                     codec: control["codec"] as? String ?? codec)
    }

    /// Why this can't be streamed, or nil when it can.
    public func problem(sizes: [SizeCap], codecs: [String]) -> String? {
        guard codecs.contains(codec) else { return "codec \(codec)" }
        guard (4000...50_000).contains(bitrateKbps) else { return "bitrate \(bitrateKbps)" }
        guard fps == 30 || fps == 60 else { return "fps \(fps)" }
        guard sizes.contains(where: { $0.width == width && $0.height == height && fps <= $0.maxFps }) else {
            return "\(width)x\(height) at \(fps) fps"
        }
        return nil
    }
}

public struct CameraInfo {
    public let id, facing, label: String
    public let sizes: [SizeCap]

    public init(id: String, facing: String, label: String, sizes: [SizeCap]) {
        self.id = id
        self.facing = facing
        self.label = label
        self.sizes = sizes
    }
}

/// HELLO. The camera controls are all "not available": step 2 of the iPhone app adds them.
public func helloJSON(cameras: [CameraInfo], codecs: [String]) -> [String: Any] {
    let list = cameras.map { camera -> [String: Any] in
        let sizes = camera.sizes.map { [$0.width, $0.height, $0.maxFps] }
        return ["id": camera.id, "facing": camera.facing, "label": camera.label, "sizes": sizes,
                "codec_sizes": Dictionary(uniqueKeysWithValues: codecs.map { ($0, sizes) }),
                "zoom": [1, 1], "torch": false, "ois": false, "eis": false,
                "iso": NSNull(), "shutter_ns": NSNull(), "focus_min_diopters": NSNull(),
                "ev": [0, 0], "ev_step": 0, "manual_wb": false]
    }
    return ["cameras": list, "codecs": codecs]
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
