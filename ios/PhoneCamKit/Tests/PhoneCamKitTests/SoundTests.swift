import XCTest
@testable import PhoneCamKit

final class SoundTests: XCTestCase {
    // The cases of the Android app's SendingTest.kt.

    func testCameraOnMicOffByDefault() {
        XCTAssertEqual(Sending(), Sending(video: true, audio: false))
        XCTAssertEqual(Sending(video: false, audio: false), Sending())   // a damaged store
    }

    func testEitherCanBeSwitchedOff() {
        let both = Sending(video: true, audio: true)
        XCTAssertEqual(both.with(video: false), Sending(video: false, audio: true))
        XCTAssertEqual(both.with(audio: false), Sending(video: true, audio: false))
    }

    func testTheLastOneOnStaysOn() {
        let micOnly = Sending(video: false, audio: true)
        XCTAssertEqual(micOnly.with(audio: false), micOnly)
        XCTAssertEqual(Sending().with(video: false), Sending())
        XCTAssertEqual(Sending().with(video: false, audio: false), Sending())
    }

    func testSwitchingBackOn() {
        XCTAssertEqual(Sending(video: false, audio: true).with(video: true), Sending(video: true, audio: true))
        XCTAssertEqual(Sending().with(audio: true), Sending(video: true, audio: true))
    }

    func testARefusedPermissionLeavesTheOther() {
        let both = Sending(video: true, audio: true)
        XCTAssertEqual(both.permitted(camera: true, mic: true), both)
        XCTAssertEqual(both.permitted(camera: true, mic: false), Sending())   // the picture goes on without sound
        XCTAssertEqual(both.permitted(camera: false, mic: true), Sending(video: false, audio: true))
        XCTAssertNil(both.permitted(camera: false, mic: false))
        XCTAssertNil(Sending().permitted(camera: false, mic: true))   // nobody asked for the microphone
        XCTAssertNil(Sending(video: false, audio: true).permitted(camera: true, mic: false))
    }

    // MARK: chunks. 96 bytes are 1 ms.

    private func sound(_ count: Int, _ value: UInt8 = 7) -> Data { Data(repeating: value, count: count) }

    func testChunkerCutsToTenMilliseconds() {
        var c = PcmChunker()
        let first = c.add(sound(1000, 1), ptsUs: 5000)
        let second = c.add(sound(920, 2), ptsUs: 5000 + 10_416)
        XCTAssertEqual(first.map(\.ptsUs) + second.map(\.ptsUs), [5000, 15_000])
        XCTAssertEqual(first.map(\.pcm), [sound(960, 1)])
        XCTAssertEqual(second.map(\.pcm), [sound(40, 1) + sound(920, 2)])
        XCTAssertEqual(c.add(sound(2000), ptsUs: 25_000).count, 2)
    }

    func testMutedSendsSilenceAtTheSamePace() {
        var c = PcmChunker()
        c.muted = true
        let quiet = c.add(sound(1920), ptsUs: 0)
        XCTAssertEqual(quiet.map(\.ptsUs), [0, 10_000])
        XCTAssertEqual(quiet.map(\.pcm), [sound(960, 0), sound(960, 0)])
        c.muted = false
        XCTAssertEqual(c.add(sound(960), ptsUs: 20_000).map(\.pcm), [sound(960)])
    }

    func testChunkerFollowsAGap() {
        var c = PcmChunker()
        _ = c.add(sound(1000, 1), ptsUs: 0)
        let after = c.add(sound(960, 2), ptsUs: 510_000)
        XCTAssertEqual(after.map(\.ptsUs), [510_000])
        XCTAssertEqual(after.map(\.pcm), [sound(960, 2)])   // nothing old in it
    }

    func testChunkerIgnoresJitter() {
        var c = PcmChunker()
        let times = [0, 14_000, 17_000, 45_000, 39_000].flatMap { c.add(sound(960), ptsUs: $0).map(\.ptsUs) }
        XCTAssertEqual(times, [0, 10_000, 20_000, 30_000, 40_000])
    }

    func testChunkerNeverGoesBack() {
        var c = PcmChunker()
        _ = c.add(sound(960), ptsUs: 1_000_000)
        XCTAssertEqual(c.add(sound(960), ptsUs: 500_000).map(\.ptsUs), [1_010_000])
    }
}
