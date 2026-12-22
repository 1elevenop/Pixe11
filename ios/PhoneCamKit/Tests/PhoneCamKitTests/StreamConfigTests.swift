import XCTest
@testable import PhoneCamKit

final class StreamConfigTests: XCTestCase {
    private let sizes = ["h264": [SizeCap(width: 1920, height: 1080, maxFps: 60), SizeCap(width: 1280, height: 720, maxFps: 60)],
                         "hevc": [SizeCap(width: 3840, height: 2160, maxFps: 60), SizeCap(width: 1920, height: 1080, maxFps: 60)]]
    private let defaults = StreamConfig()
    private let safe = StreamConfig(width: 1280, height: 720, bitrateKbps: 6000)
    private let good = StreamConfig(width: 1280, height: 720, bitrateKbps: 8000)
    private let bad = StreamConfig(width: 3840, height: 2160, bitrateKbps: 50_000, codec: "hevc")

    func testSizeDependsOnCodec() {
        XCTAssertNotNil(StreamConfig(width: 3840, height: 2160).problem(sizes: sizes))
        XCTAssertNil(StreamConfig(width: 3840, height: 2160, fps: 60, codec: "hevc").problem(sizes: sizes))
        XCTAssertNotNil(StreamConfig(codec: "av1").problem(sizes: sizes))
    }

    func testFitToFallsBackInOrder() {
        let front = ["hevc": [SizeCap(width: 1920, height: 1080, maxFps: 30)]]
        let big = StreamConfig(width: 3840, height: 2160, fps: 60, bitrateKbps: 40_000, codec: "hevc")
        XCTAssertEqual(big.fitTo(front), StreamConfig(width: 1920, height: 1080, fps: 30, bitrateKbps: 40_000, codec: "hevc"))
        XCTAssertNil(StreamConfig().fitTo(front))   // the codec is kept, so nothing fits
        XCTAssertEqual(big.fitTo(sizes), big)
        let slow4K = ["hevc": [SizeCap(width: 3840, height: 2160, maxFps: 30), SizeCap(width: 1920, height: 1080, maxFps: 60)]]
        XCTAssertEqual(big.fitTo(slow4K)?.fps, 30)
        XCTAssertEqual(big.fitTo(slow4K)?.width, 3840)   // the same size matters more than the speed
        XCTAssertEqual(StreamConfig(fps: 60).fitTo(["h264": [SizeCap(width: 1280, height: 720, maxFps: 60)]]),
                       StreamConfig(width: 1280, height: 720, fps: 60))
    }

    // The cases of the Android app's ConfigFallbackTest.kt.

    func testNoLastGoodFallsBackToDefaultsThenSafeThenStops() {
        var f = ConfigFallback()
        XCTAssertEqual(f.failed(bad, sizes: sizes), defaults)
        XCTAssertEqual(f.failed(defaults, sizes: sizes), safe)
        XCTAssertNil(f.failed(safe, sizes: sizes))
    }

    func testRevertsToLastGoodThenDefaults() {
        var f = ConfigFallback()
        f.succeeded(good)
        XCTAssertEqual(f.failed(bad, sizes: sizes), good)
        XCTAssertEqual(f.failed(good, sizes: sizes), defaults)
        XCTAssertEqual(f.failed(defaults, sizes: sizes), safe)
        XCTAssertNil(f.failed(safe, sizes: sizes))
    }

    func testLastGoodEqualToDefaultsIsTriedOnce() {
        var f = ConfigFallback()
        f.succeeded(defaults)
        XCTAssertEqual(f.failed(bad, sizes: sizes), defaults)
        XCTAssertEqual(f.failed(defaults, sizes: sizes), safe)
    }

    func testAFailingLastGoodIsNotRetried() {
        var f = ConfigFallback()
        f.succeeded(good)
        XCTAssertEqual(f.failed(good, sizes: sizes), defaults)
    }

    func testSuccessStartsAFreshEpisode() {
        var f = ConfigFallback()
        f.succeeded(good)
        XCTAssertEqual(f.failed(bad, sizes: sizes), good)
        f.succeeded(good)
        XCTAssertEqual(f.failed(bad, sizes: sizes), good)
        XCTAssertEqual(f.failed(good, sizes: sizes), defaults)
    }

    func testNewEpisodeAllowsRetryAfterGivingUp() {
        var f = ConfigFallback()
        for config in [bad, defaults, safe] { _ = f.failed(config, sizes: sizes) }
        XCTAssertNil(f.failed(safe, sizes: sizes))
        f.newEpisode()
        XCTAssertEqual(f.failed(bad, sizes: sizes), defaults)
    }

    func testSuccessUpdatesLastGood() {
        var f = ConfigFallback()
        XCTAssertNil(f.lastGood)
        f.succeeded(good)
        XCTAssertEqual(f.lastGood, good)
    }

    func testFallbackFitsTheLens() {
        let small = ["h264": [SizeCap(width: 1280, height: 720, maxFps: 30)]]
        var f = ConfigFallback()
        f.succeeded(defaults)   // on another lens
        XCTAssertEqual(f.failed(bad, sizes: small), StreamConfig(width: 1280, height: 720))
        XCTAssertEqual(f.failed(StreamConfig(width: 1280, height: 720), sizes: small), safe)
        f = ConfigFallback()
        XCTAssertEqual(f.failed(bad, sizes: [:]), safe)   // nothing known: only the last resort
    }
}
