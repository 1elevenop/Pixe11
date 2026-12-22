import XCTest
@testable import PhoneCamKit

/// The same cases as the Android app's AuthThrottleTest.kt.
final class PairingTests: XCTestCase {
    private func fail(_ t: inout AuthThrottle, _ times: Int, now: Int64 = 0) {
        for _ in 0..<times { _ = t.failed(now: now) }
    }

    func testFourTyposAreFreeAndTheFifthCostsThirtySeconds() {
        var t = AuthThrottle()
        for _ in 0..<4 {
            XCTAssertFalse(t.failed(now: 0))
            XCTAssertEqual(t.lockoutRemaining(now: 0), 0)
        }
        fail(&t, 1)
        XCTAssertEqual(t.lockoutRemaining(now: 0), 30_000)
        XCTAssertEqual(t.lockoutRemaining(now: 29_999), 1)
        XCTAssertEqual(t.lockoutRemaining(now: 30_000), 0)
    }

    func testLockoutsDoubleUpToOneHour() {
        var t = AuthThrottle(), now: Int64 = 0, lockouts: [Int64] = []
        for _ in 0..<10 {
            fail(&t, 5, now: now)
            lockouts.append(t.lockoutRemaining(now: now))
            now += lockouts.last!
        }
        XCTAssertEqual(lockouts, [30_000, 60_000, 120_000, 240_000, 480_000, 960_000, 1_920_000,
                                  3_600_000, 3_600_000, 3_600_000])
        var many = AuthThrottle(initialFailures: 999_999)   // no overflow
        fail(&many, 1)
        XCTAssertEqual(many.lockoutRemaining(now: 0), 3_600_000)
    }

    func testSlowGuessingStillLocksOut() {
        var t = AuthThrottle()
        for i: Int64 in 0..<5 { fail(&t, 1, now: i * 600_000) }
        XCTAssertGreaterThan(t.lockoutRemaining(now: 4 * 600_000), 0)
        XCTAssertEqual(t.failures, 5)
    }

    func testCodeRotatesEveryTwentyFailures() {
        var t = AuthThrottle(), rotations: [Int64] = []
        for i: Int64 in 1...60 where t.failed(now: i * 10_000_000) { rotations.append(i) }
        XCTAssertEqual(rotations, [20, 40, 60])
    }

    func testSuccessResetsEscalationAndRotationCount() {
        var t = AuthThrottle()
        fail(&t, 19)
        t.succeeded()
        XCTAssertEqual(t.failures, 0)
        XCTAssertEqual(t.lockoutRemaining(now: 0), 0)
        fail(&t, 4)
        XCTAssertEqual(t.lockoutRemaining(now: 0), 0)
        XCTAssertFalse(t.failed(now: 0))
        XCTAssertEqual(t.lockoutRemaining(now: 0), 30_000)
    }

    func testStoredCountKeepsEscalationAfterRestart() {
        var t = AuthThrottle(initialFailures: 35)
        XCTAssertEqual(t.lockoutRemaining(now: 0), 0)
        fail(&t, 4)
        XCTAssertTrue(t.failed(now: 0))
        XCTAssertEqual(t.lockoutRemaining(now: 0), 3_600_000)
        var nineteen = AuthThrottle(initialFailures: 19)
        XCTAssertTrue(nineteen.failed(now: 0))
    }

    func testBruteForcingTheCodeTakesWeeks() {
        var t = AuthThrottle(), now: Int64 = 0
        for _ in 0..<10_000 {
            now += t.lockoutRemaining(now: now)
            fail(&t, 1, now: now)
        }
        XCTAssertGreaterThan(now, 80 * 86_400_000)
    }

    func testCode() {
        var old = "1234", seen = Set<String>()
        for _ in 0..<1000 {
            let code = newPairingCode(avoiding: old)
            XCTAssertNotNil(code.range(of: "^[0-9]{4}$", options: .regularExpression), code)
            XCTAssertNotEqual(code, old)
            seen.insert(code)
            old = code
        }
        XCTAssertGreaterThan(seen.count, 800)
        XCTAssertTrue(seen.contains { $0.hasPrefix("0") })   // leading zeros are kept
    }
}
