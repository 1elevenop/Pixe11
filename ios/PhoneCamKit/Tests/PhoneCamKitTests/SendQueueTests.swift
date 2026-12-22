import XCTest
@testable import PhoneCamKit

/// The cases of the Android app's SendQueueTest.kt, without the ones about blocked threads.
final class SendQueueTests: XCTestCase {
    private var now: Int64 = 0
    private var needKey = 0
    private var dead = 0
    private var q: SendQueue!

    override func setUp() {
        now = 0; needKey = 0; dead = 0
        q = SendQueue { [unowned self] in now }
        q.onNeedKeyframe = { [unowned self] in needKey += 1 }
        q.onDead = { [unowned self] in dead += 1 }
    }

    private func f(_ tag: UInt8, _ size: Int = 1) -> Data { Data(repeating: tag, count: size) }

    private func drain() -> [UInt8] {
        var out: [UInt8] = []
        while let frame = q.next() { out.append(frame[0]) }
        return out
    }

    func testStaleVideoIsDroppedUntilTheNextKeyframe() {
        q.offerVideo(keyframe: true, f(1))
        q.offerVideo(keyframe: false, f(2))
        now = 200
        q.offerVideo(keyframe: false, f(3))   // exactly 200 ms old: kept
        XCTAssertEqual(needKey, 0)
        now = 201
        q.offerVideo(keyframe: false, f(4))   // drops everything, itself included
        q.offerVideo(keyframe: false, f(5))
        XCTAssertNil(q.next())
        q.offerVideo(keyframe: true, f(6))
        q.offerVideo(keyframe: false, f(7))
        XCTAssertEqual(drain(), [6, 7])
        XCTAssertEqual(needKey, 1)
    }

    func testAudioAndControlAreNeverDropped() {
        q.offerVideo(keyframe: true, f(1))
        q.offerOther(f(10))
        q.offerVideo(keyframe: false, f(2))
        q.offerOther(f(11))
        now = 300
        q.offerVideo(keyframe: false, f(3))
        q.offerOther(f(12))
        q.offerVideo(keyframe: true, f(4))
        XCTAssertEqual(drain(), [10, 11, 12, 4])
    }

    func testKeyframeThatTriggersTheDropIsSent() {
        q.offerVideo(keyframe: true, f(1))
        now = 300
        q.offerVideo(keyframe: true, f(2))
        q.offerVideo(keyframe: false, f(3))
        XCTAssertEqual(drain(), [2, 3])
        XCTAssertEqual(needKey, 0)
    }

    func testDropsAboveFourMebibytes() {
        let half = 2 << 20
        q.offerVideo(keyframe: true, f(1, half))
        q.offerVideo(keyframe: false, f(2, half))      // exactly 4 MiB: kept
        XCTAssertEqual(needKey, 0)
        q.offerVideo(keyframe: false, f(3))
        XCTAssertEqual(needKey, 1)
        XCTAssertEqual(drain(), [])
        q.offerVideo(keyframe: true, f(4, half))       // the byte count started again
        q.offerVideo(keyframe: false, f(5, half))
        XCTAssertEqual(drain(), [4, 5])
    }

    func testOneHugeKeyframeStillPasses() {
        q.offerVideo(keyframe: true, f(1, 5 << 20))
        XCTAssertEqual(drain(), [1])
    }

    func testWaitForKeyframeSkipsDeltasWithoutAsking() {
        q.waitForKeyframe()
        q.offerVideo(keyframe: false, f(1))
        q.offerVideo(keyframe: true, f(2))
        q.offerVideo(keyframe: false, f(3))
        XCTAssertEqual(drain(), [2, 3])
        XCTAssertEqual(needKey, 0)
    }

    func testDeadOnceAfterThreeSeconds() {
        q.offerOther(f(1))
        now = 3000
        q.offerOther(f(2))
        XCTAssertEqual(dead, 0)
        now = 3001
        q.offerVideo(keyframe: true, f(3))
        XCTAssertEqual(dead, 1)
        q.offerOther(f(4))
        XCTAssertEqual(dead, 1)
    }

    func testDrainedQueueIsNeverDead() {
        q.offerOther(f(1))
        _ = q.next()
        now = 10_000
        q.offerOther(f(2))
        XCTAssertEqual(dead, 0)
    }

    func testCallbacksMayCallBackIntoTheQueue() {
        q.onNeedKeyframe = { [unowned self] in q.offerVideo(keyframe: true, f(9)) }
        q.onDead = { [unowned self] in q.close() }
        q.offerVideo(keyframe: true, f(1))
        now = 300
        q.offerVideo(keyframe: false, f(2))
        XCTAssertEqual(drain(), [9])
        q.offerOther(f(3))
        now = 4000
        q.offerOther(f(4))
        XCTAssertNil(q.next())
    }

    func testClosedQueueGivesAndTakesNothing() {
        q.offerOther(f(1))
        q.close()
        XCTAssertNil(q.next())
        q.offerOther(f(2))
        q.offerVideo(keyframe: true, f(3))
        XCTAssertNil(q.next())
    }
}
