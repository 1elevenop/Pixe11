import XCTest
@testable import PhoneCamKit

/// A connection that records what it is given. `autoDone: false` plays a slow network.
private final class FakeLink: Link {
    var sent: [(MsgType, Data)] = []
    var pending: [() -> Void] = []
    var closed = false
    private let autoDone: Bool

    init(autoDone: Bool = true) { self.autoDone = autoDone }

    private func record(_ data: Data) {
        var parser = FrameParser()
        parser.append(data)
        while let message = try! parser.next() { sent.append(message) }
    }

    func send(_ data: Data, done: @escaping () -> Void) {
        record(data)
        if autoDone { done() } else { pending.append(done) }
    }

    func finish(sending data: Data) { record(data); closed = true }
    func close() { closed = true }

    var types: [MsgType] { sent.map(\.0) }
    func json(_ index: Int) -> NSDictionary? {
        (try? JSONSerialization.jsonObject(with: sent[index].1)) as? NSDictionary
    }
}

private final class Recorder: ServerDelegate {
    var ready = 0, gone = 0, keyframes = 0, rotations = 0
    var controls: [[String: Any]] = [], failures: [Int] = []

    func hello() -> [String: Any] { ["codecs": ["h264"]] }
    func clientReady() { ready += 1 }
    func clientGone() { gone += 1 }
    func keyframeNeeded() { keyframes += 1 }
    func control(_ message: [String: Any]) { controls.append(message) }
    func failuresChanged(_ count: Int) { failures.append(count) }
    func rotatedCode() -> String { rotations += 1; return "777\(rotations)" }
}

final class ServerCoreTests: XCTestCase {
    private var now: Int64 = 0
    private var core: ServerCore!
    private var seen: Recorder!

    override func setUp() {
        now = 0
        make(failures: 0)
    }

    private func make(failures: Int) {
        core = ServerCore(code: "4827", failures: failures) { [unowned self] in now }
        seen = Recorder()
        core.delegate = seen
        core.setConfig(["fps": 30])
    }

    private func open(autoDone: Bool = true) -> FakeLink {
        let link = FakeLink(autoDone: autoDone)
        core.opened(link)
        return link
    }

    @discardableResult
    private func auth(_ code: String = "4827", autoDone: Bool = true) -> FakeLink {
        let link = open(autoDone: autoDone)
        core.received(Wire.json(.auth, ["code": code]), from: link)
        return link
    }

    func testPairingOrder() {
        let link = auth()
        XCTAssertEqual(link.types, [.authOK, .hello, .config])
        XCTAssertEqual(link.json(1), ["codecs": ["h264"]])
        XCTAssertEqual(link.json(2), ["fps": 30])
        XCTAssertTrue(core.hasClient)
        XCTAssertEqual([seen.ready, seen.keyframes], [1, 1])
        core.sendVideo(keyframe: false, ptsUs: 1, Data([1]))
        XCTAssertEqual(link.sent.count, 3)
        core.sendVideo(keyframe: true, ptsUs: 2, Data([2]))
        core.sendVideo(keyframe: false, ptsUs: 3, Data([3]))
        core.sendStatus(["battery": 80])
        core.setConfig(["fps": 60])
        XCTAssertEqual(link.types.suffix(4), [.video, .video, .status, .config])
        XCTAssertEqual(link.sent[3].1, Wire.video(keyframe: true, ptsUs: 2, Data([2])))
        XCTAssertEqual(link.json(6), ["fps": 60])
        XCTAssertEqual(seen.failures, [])
    }

    func testNothingBeforePairing() {
        let link = open()
        core.sendVideo(keyframe: true, ptsUs: 1, Data([1]))
        core.sendStatus(["battery": 80])
        core.setConfig(["fps": 60])
        XCTAssertEqual(link.sent.count, 0)
        XCTAssertFalse(core.hasClient)
    }

    func testAudioReachesOnlyAPairedClient() {
        let waiting = open()
        core.sendAudio(ptsUs: 1, Data([1, 2]))
        XCTAssertTrue(waiting.sent.isEmpty)
        let link = auth()
        core.sendAudio(ptsUs: 258, Data([1, 2]))
        XCTAssertEqual(link.types.last, .audio)
        XCTAssertEqual(link.sent.last?.1, Data([0, 0, 0, 0, 0, 0, 1, 2, 1, 2]))
        XCTAssertTrue(waiting.sent.isEmpty)
    }

    func testWrongCode() {
        let good = auth(), bad = auth("0000")
        XCTAssertEqual(bad.types, [.authFail])
        XCTAssertEqual(bad.json(0), ["reason": "bad_code"])
        XCTAssertTrue(bad.closed)
        XCTAssertEqual(seen.failures, [1])
        XCTAssertFalse(good.closed)
        XCTAssertEqual([seen.ready, seen.gone], [1, 0])
    }

    func testFirstMessageMustBeAuth() {
        let early = open()
        core.received(Wire.json(.control, ["cmd": "keyframe"]), from: early)
        XCTAssertTrue(early.closed)
        XCTAssertEqual(early.sent.count, 0)
        let junk = open()
        core.received(Wire.frame(.auth, Data("not json".utf8)), from: junk)
        XCTAssertEqual(junk.types, [.authFail])
        XCTAssertFalse(core.hasClient)
        XCTAssertEqual(seen.controls.count, 0)
    }

    func testLockout() {
        for _ in 0..<5 { auth("0000") }
        now = 1
        let right = auth()
        XCTAssertEqual(right.json(0), ["reason": "rate_limited", "retry_after_s": 30])
        XCTAssertTrue(right.closed)
        XCTAssertEqual(seen.failures, [1, 2, 3, 4, 5])
        now = 30_001
        XCTAssertEqual(auth().types.first, .authOK)
        XCTAssertEqual(seen.failures.last, 0)
    }

    func testRotation() {
        make(failures: 19)
        XCTAssertEqual(auth("0000").types, [.authFail])
        XCTAssertEqual(seen.rotations, 1)
        XCTAssertEqual(core.code, "7771")
        now = 4_000_000
        XCTAssertEqual(auth("4827").types, [.authFail])
        XCTAssertEqual(auth("7771").types.first, .authOK)
    }

    func testNewClientReplacesOld() {
        let old = auth(), new = auth()
        XCTAssertTrue(old.closed)
        core.closed(old)
        XCTAssertEqual(seen.gone, 0)
        let before = old.sent.count
        core.sendVideo(keyframe: true, ptsUs: 1, Data([1]))
        XCTAssertEqual(old.sent.count, before)
        XCTAssertEqual(new.types.last, .video)
        core.received(Wire.json(.control, ["cmd": "x"]), from: old)
        XCTAssertEqual(seen.controls.count, 0)
    }

    func testClientLeaves() {
        let link = auth()
        core.closed(link)
        core.closed(link)
        XCTAssertEqual(seen.gone, 1)
        XCTAssertFalse(core.hasClient)
    }

    func testLimits() {
        let waiting = (0..<4).map { _ in open() }, fifth = open()
        XCTAssertTrue(fifth.closed)
        XCTAssertFalse(waiting.contains(where: \.closed))
        now = 4999
        core.tick()
        XCTAssertFalse(waiting.contains(where: \.closed))
        now = 5000
        core.tick()
        XCTAssertTrue(waiting.allSatisfy(\.closed))

        let paired = auth()
        now = 60_000
        core.tick()
        XCTAssertFalse(paired.closed)   // the limit is only for unpaired links

        let big = open()
        core.received(Wire.frame(.auth, Data(count: 1025)).prefix(5), from: big)
        XCTAssertTrue(big.closed)
    }

    func testControlReachesDelegate() {
        let link = open()
        // AUTH and the first command may arrive together, and a command may be larger than 1 KiB.
        core.received(Wire.json(.auth, ["code": "4827"])
            + Wire.json(.control, ["cmd": "stream", "note": String(repeating: "x", count: 2000)]), from: link)
        core.received(Wire.frame(.control, Data("not json".utf8)), from: link)
        core.received(Wire.json(.control, ["cmd": "keyframe"]), from: link)
        XCTAssertEqual(seen.controls.compactMap { $0["cmd"] as? String }, ["stream", "keyframe"])
        XCTAssertFalse(link.closed)
        core.received(Data([99, 0, 0, 0, 0]), from: link)
        XCTAssertTrue(link.closed)
        XCTAssertEqual(seen.gone, 1)
    }

    func testOneSendAtATime() {
        let link = auth(autoDone: false)
        XCTAssertEqual(link.types, [.authOK])
        link.pending.removeFirst()()
        XCTAssertEqual(link.types, [.authOK, .hello])
        link.pending.removeFirst()()
        link.pending.removeFirst()()
        XCTAssertEqual(link.types, [.authOK, .hello, .config])
        XCTAssertEqual(link.pending.count, 0)
        core.sendStatus(["battery": 1])
        XCTAssertEqual(link.types.last, .status)
    }

    func testStalledClientIsDropped() {
        let link = auth(autoDone: false)
        now = 3001
        core.sendStatus(["battery": 1])
        XCTAssertTrue(link.closed)
        XCTAssertEqual(seen.gone, 1)
        XCTAssertFalse(core.hasClient)
        link.pending.removeFirst()()   // a late "done" sends nothing more
        XCTAssertEqual(link.types, [.authOK])
    }

    func testRestartAfterStop() {
        let link = auth(), idle = open()
        core.stop()
        XCTAssertTrue(link.closed && idle.closed)
        core.closed(link)
        XCTAssertEqual(seen.gone, 0)
        XCTAssertFalse(core.hasClient)
        XCTAssertEqual(auth().types, [.authOK, .hello, .config])
    }
}
