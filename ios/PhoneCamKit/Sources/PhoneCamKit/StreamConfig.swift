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

    /// Why this can't be streamed with these sizes per codec, or nil when it can.
    public func problem(sizes: [String: [SizeCap]]) -> String? {
        guard let sizes = sizes[codec] else { return "codec \(codec)" }
        guard (4000...50_000).contains(bitrateKbps) else { return "bitrate \(bitrateKbps)" }
        guard fps == 30 || fps == 60 else { return "fps \(fps)" }
        guard sizes.contains(where: { $0.width == width && $0.height == height && fps <= $0.maxFps }) else {
            return "\(width)x\(height) at \(fps) fps"
        }
        return nil
    }

    /// This config if it can be streamed, else the closest that can: the codec and bitrate stay.
    public func fitTo(_ sizes: [String: [SizeCap]]) -> StreamConfig? {
        [(width, height), (1920, 1080), (1280, 720)].lazy
            .flatMap { size in [fps, 30].map { StreamConfig(width: size.0, height: size.1, fps: $0, bitrateKbps: bitrateKbps, codec: codec) } }
            .first { $0.problem(sizes: sizes) == nil }
    }
}

/// Which config to run after one fails: the last one that gave video, then the default, then 720p at a
/// low bitrate. Each is tried once, until one works or `newEpisode` (a new client).
public struct ConfigFallback {
    static let safe = StreamConfig(width: 1280, height: 720, fps: 30, bitrateKbps: 6000)

    public private(set) var lastGood: StreamConfig?
    private var tried: [StreamConfig] = []

    public init() {}

    /// `config` gave video.
    public mutating func succeeded(_ config: StreamConfig) {
        lastGood = config
        tried = []
    }

    public mutating func newEpisode() {
        tried = []
    }

    /// The next config to try on a lens with these sizes, or nil to stay stopped.
    public mutating func failed(_ config: StreamConfig, sizes: [String: [SizeCap]]) -> StreamConfig? {
        tried.append(config)
        let next = [lastGood?.fitTo(sizes), StreamConfig().fitTo(sizes), Self.safe]
        return next.compactMap { $0 }.first { !tried.contains($0) }
    }
}
