import Foundation

/// What the phone sends to the PC. Off really stops the work. At least one stays on: sending
/// nothing is what Stop is for.
public struct Sending: Equatable {
    public private(set) var video: Bool, audio: Bool

    public init(video: Bool = true, audio: Bool = false) {
        self.video = video || !audio
        self.audio = audio
    }

    /// Unchanged when both would be off.
    public func with(video: Bool? = nil, audio: Bool? = nil) -> Sending {
        let video = video ?? self.video, audio = audio ?? self.audio
        return video || audio ? Sending(video: video, audio: audio) : self
    }

    /// What is left when iOS or the user refuses the camera or the microphone; nil when nothing is.
    public func permitted(camera: Bool, mic: Bool) -> Sending? {
        let video = video && camera, audio = audio && mic
        return video || audio ? Sending(video: video, audio: audio) : nil
    }
}

/// Cuts sound (s16le, mono, 48 kHz) into the protocol's 10 ms chunks, evenly spaced in time.
public struct PcmChunker {
    private static let chunkBytes = 960, chunkUs: Int64 = 10_000, gapUs: Int64 = 50_000

    /// Sends silence at the same pace, so the PC notices nothing but the quiet.
    public var muted = false
    private var rest = Data()
    /// The time of the first byte in `rest`.
    private var nextUs: Int64?

    public init() {}

    /// `ptsUs`: the time of the first sample. Small differences are ignored; after a gap the time jumps
    /// forward with the sound. It never goes back.
    public mutating func add(_ pcm: Data, ptsUs: Int64) -> [(ptsUs: Int64, pcm: Data)] {
        let restUs = Int64(rest.count) * Self.chunkUs / Int64(Self.chunkBytes)
        var time = nextUs ?? ptsUs
        if ptsUs - (time + restUs) > Self.gapUs {
            rest = Data()
            time = ptsUs
        }
        rest.append(pcm)
        var chunks: [(ptsUs: Int64, pcm: Data)] = []
        var used = 0
        while rest.count - used >= Self.chunkBytes {
            let start = rest.startIndex + used
            chunks.append((time, muted ? Data(count: Self.chunkBytes) : Data(rest[start..<(start + Self.chunkBytes)])))
            used += Self.chunkBytes
            time += Self.chunkUs
        }
        rest = Data(rest.dropFirst(used))
        nextUs = time
        return chunks
    }
}
