import Foundation

/// One connection, as the server rules see it.
public protocol Link: AnyObject {
    /// `done`: ready for the next one.
    func send(_ data: Data, done: @escaping () -> Void)
    /// Send, then close.
    func finish(sending data: Data)
    func close()
}

/// All calls come on the server queue.
public protocol ServerDelegate: AnyObject {
    func hello() -> [String: Any]
    func clientReady()
    /// Not called for a client that a newer one replaced, nor after `stop`.
    func clientGone()
    func keyframeNeeded()
    func control(_ message: [String: Any])
    /// Wrong codes since the last pairing: store it.
    func failuresChanged(_ count: Int)
    /// Returns a new code, already stored.
    func rotatedCode() -> String
}

/// Pairing and session rules of the phone's server, the same as the Android app's StreamServer.kt:
/// one paired client, a newly paired one replaces it, nothing is sent before pairing.
///
/// Not thread-safe: every call must come on one serial queue.
public final class ServerCore {
    private static let maxUnpaired = 4, authTimeoutMs: Int64 = 5000, maxAuthPayload = 1024

    private final class Session {
        let link: Link, openedAt: Int64
        var parser = FrameParser(maxPayload: ServerCore.maxAuthPayload)
        /// Exists once paired.
        var queue: SendQueue?
        var sending = false

        init(link: Link, openedAt: Int64) {
            self.link = link
            self.openedAt = openedAt
        }
    }

    public weak var delegate: ServerDelegate?
    public private(set) var code: String

    private let clock: () -> Int64
    private var throttle: AuthThrottle
    private var sessions: [ObjectIdentifier: Session] = [:]
    private var client: Session?
    private var config: Data?

    public init(code: String, failures: Int, clock: @escaping () -> Int64) {
        self.code = code
        self.clock = clock
        throttle = AuthThrottle(initialFailures: failures)
    }

    public var hasClient: Bool { client != nil }

    // MARK: connections

    public func opened(_ link: Link) {
        guard sessions.values.filter({ $0.queue == nil }).count < Self.maxUnpaired else {
            link.close()
            return
        }
        sessions[ObjectIdentifier(link)] = Session(link: link, openedAt: clock())
    }

    public func received(_ data: Data, from link: Link) {
        guard let session = sessions[ObjectIdentifier(link)] else { return }
        session.parser.append(data)
        do {
            // A message can end the session, so look again before each one.
            while isOpen(session), let (type, payload) = try session.parser.next() {
                handle(type, payload, session)
            }
        } catch {
            drop(session)
        }
    }

    public func closed(_ link: Link) {
        if let session = sessions[ObjectIdentifier(link)] { drop(session) }
    }

    /// Every second: closes links that did not pair in time.
    public func tick() {
        let now = clock()
        for session in Array(sessions.values) where session.queue == nil && now - session.openedAt >= Self.authTimeoutMs {
            drop(session)
        }
    }

    /// Closes every link. New ones may be opened afterwards.
    public func stop() {
        let all = Array(sessions.values)
        client = nil
        sessions = [:]
        all.forEach(close)
    }

    // MARK: sending

    /// Kept for later clients, and sent now to a paired one.
    public func setConfig(_ json: [String: Any]) {
        let frame = Wire.json(.config, json)
        config = frame
        offer(frame)
    }

    public func sendVideo(keyframe: Bool, ptsUs: Int64, _ annexB: Data) {
        guard let client else { return }
        client.queue?.offerVideo(keyframe: keyframe,
                                 Wire.frame(.video, Wire.video(keyframe: keyframe, ptsUs: ptsUs, annexB)))
        pump(client)
    }

    public func sendAudio(ptsUs: Int64, _ pcm: Data) {
        guard client != nil else { return }
        offer(Wire.frame(.audio, Wire.audio(ptsUs: ptsUs, pcm)))
    }

    public func sendStatus(_ json: [String: Any]) {
        offer(Wire.json(.status, json))
    }

    private func offer(_ frame: Data) {
        guard let client else { return }
        client.queue?.offerOther(frame)
        pump(client)
    }

    private func pump(_ session: Session) {
        guard isOpen(session), !session.sending, let frame = session.queue?.next() else { return }
        session.sending = true
        session.link.send(frame) { [weak self, weak session] in
            guard let self, let session else { return }
            session.sending = false
            self.pump(session)
        }
    }

    // MARK: messages

    private func handle(_ type: MsgType, _ payload: Data, _ session: Session) {
        let json = (try? JSONSerialization.jsonObject(with: payload)) as? [String: Any]
        if session.queue != nil {
            if type == .control, let json { delegate?.control(json) }
            return
        }
        guard type == .auth else {
            drop(session)
            return
        }
        if let refusal = checkCode(json?["code"] as? String ?? "") {
            sessions[ObjectIdentifier(session.link)] = nil
            session.link.finish(sending: Wire.json(.authFail, refusal))
        } else {
            pair(session)
        }
    }

    /// Nil when the code is right. During a lockout the code is not looked at and does not count.
    private func checkCode(_ given: String) -> [String: Any]? {
        let now = clock(), wait = throttle.lockoutRemaining(now: now)
        if wait > 0 {
            return ["reason": "rate_limited", "retry_after_s": Int((wait + 999) / 1000)]
        }
        if Self.same(given, code) {
            if throttle.failures > 0 {
                throttle.succeeded()
                delegate?.failuresChanged(0)
            }
            return nil
        }
        let rotate = throttle.failed(now: now)
        delegate?.failuresChanged(throttle.failures)
        if rotate, let new = delegate?.rotatedCode() { code = new }
        return ["reason": "bad_code"]
    }

    /// Looks at every byte, so the time taken does not tell which digit was wrong.
    private static func same(_ a: String, _ b: String) -> Bool {
        let a = Array(a.utf8), b = Array(b.utf8)
        guard a.count == b.count else { return false }
        return zip(a, b).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
    }

    private func pair(_ session: Session) {
        let queue = SendQueue(clock: clock)
        queue.onNeedKeyframe = { [weak self] in self?.delegate?.keyframeNeeded() }
        queue.onDead = { [weak self, weak session] in
            if let self, let session { self.drop(session) }
        }
        queue.waitForKeyframe()   // a new client must start on a keyframe
        queue.offerOther(Wire.frame(.authOK, Data()))
        queue.offerOther(Wire.json(.hello, delegate?.hello() ?? [:]))
        if let config { queue.offerOther(config) }
        session.queue = queue
        session.parser.maxPayload = Wire.maxPayload

        let old = client
        client = session
        if let old {
            sessions[ObjectIdentifier(old.link)] = nil
            close(old)
        }
        pump(session)
        delegate?.clientReady()
        delegate?.keyframeNeeded()
    }

    // MARK: closing

    private func isOpen(_ session: Session) -> Bool {
        sessions[ObjectIdentifier(session.link)] === session
    }

    private func drop(_ session: Session) {
        guard isOpen(session) else { return }
        sessions[ObjectIdentifier(session.link)] = nil
        let wasClient = client === session
        if wasClient { client = nil }
        close(session)
        if wasClient { delegate?.clientGone() }
    }

    private func close(_ session: Session) {
        session.queue?.close()
        session.link.close()
    }
}
