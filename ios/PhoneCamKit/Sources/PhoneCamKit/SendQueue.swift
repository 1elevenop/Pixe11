import Foundation

/// Outgoing messages, with the Android app's "drop to the next keyframe" rule for video.
///
/// When the oldest queued video is older than 200 ms, or queued video would pass 4 MiB, all of it
/// is dropped; delta frames are then skipped until a keyframe, and `onNeedKeyframe` fires once.
/// Audio and control are never dropped. If any message waits longer than 3 s the connection is
/// stuck, and `onDead` fires once.
///
/// Not thread-safe: the server queue owns it. Callbacks fire after the state is up to date, so
/// they may call back into the queue.
public final class SendQueue {
    private static let maxAgeMs: Int64 = 200, maxVideoBytes = 4 << 20, deadAfterMs: Int64 = 3000

    private struct Entry {
        let frame: Data, isVideo: Bool, queuedAt: Int64
    }

    public var onNeedKeyframe: () -> Void = {}
    public var onDead: () -> Void = {}

    private let clock: () -> Int64
    private var entries: [Entry] = []
    private var videoBytes = 0
    private var awaitingKeyframe = false
    private var closed = false
    private var deadFired = false

    public init(clock: @escaping () -> Int64) {
        self.clock = clock
    }

    public func offerVideo(keyframe: Bool, _ frame: Data) {
        guard !closed else { return }
        let now = clock(), dead = becameDead(now)
        var needKeyframe = false
        if keyframe {
            awaitingKeyframe = false
        }
        if !awaitingKeyframe, let oldest = entries.first(where: \.isVideo),
           now - oldest.queuedAt > Self.maxAgeMs || videoBytes + frame.count > Self.maxVideoBytes {
            entries.removeAll(where: \.isVideo)
            videoBytes = 0
            awaitingKeyframe = !keyframe
            needKeyframe = !keyframe
        }
        if !awaitingKeyframe {
            entries.append(Entry(frame: frame, isVideo: true, queuedAt: now))
            videoBytes += frame.count
        }
        if needKeyframe { onNeedKeyframe() }
        if dead { onDead() }
    }

    public func offerOther(_ frame: Data) {
        guard !closed else { return }
        let now = clock(), dead = becameDead(now)
        entries.append(Entry(frame: frame, isVideo: false, queuedAt: now))
        if dead { onDead() }
    }

    /// Skips delta frames until the next keyframe, without firing `onNeedKeyframe`.
    public func waitForKeyframe() {
        awaitingKeyframe = true
    }

    public func next() -> Data? {
        guard !entries.isEmpty else { return nil }
        let entry = entries.removeFirst()
        if entry.isVideo { videoBytes -= entry.frame.count }
        return entry.frame
    }

    /// Empties the queue and ignores everything offered later.
    public func close() {
        closed = true
        entries = []
        videoBytes = 0
    }

    private func becameDead(_ now: Int64) -> Bool {
        guard !deadFired, let oldest = entries.first, now - oldest.queuedAt > Self.deadAfterMs else { return false }
        deadFired = true
        return true
    }
}
