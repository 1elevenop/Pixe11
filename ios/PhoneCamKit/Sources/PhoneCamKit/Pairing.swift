import Foundation

/// Slows down code guessing, with the Android app's rules: every 5th wrong code in a row locks
/// pairing out (30 s, doubling to 1 h) and every 20th asks for a new code. Times are in ms.
public struct AuthThrottle {
    private static let failuresPerLockout = 5, rotateAfter = 20
    private static let baseLockoutMs: Int64 = 30_000, maxLockoutMs: Int64 = 3_600_000

    /// Wrong codes since the last successful pairing.
    public private(set) var failures: Int
    private var lockedUntil = Int64.min

    public init(initialFailures: Int = 0) {
        failures = max(0, initialFailures)
    }

    public func lockoutRemaining(now: Int64) -> Int64 {
        now < lockedUntil ? lockedUntil - now : 0
    }

    /// Records a wrong code. True when the pairing code must change now.
    public mutating func failed(now: Int64) -> Bool {
        failures += 1
        if failures % Self.failuresPerLockout == 0 {
            let doublings = min(failures / Self.failuresPerLockout - 1, 7)   // 30 s << 7 is past the cap
            lockedUntil = now + min(Self.baseLockoutMs << Int64(doublings), Self.maxLockoutMs)
        }
        return failures % Self.rotateAfter == 0
    }

    public mutating func succeeded() {
        failures = 0
        lockedUntil = .min
    }
}

/// Four random digits, never the same as `old`.
public func newPairingCode(avoiding old: String? = nil) -> String {
    var random = SystemRandomNumberGenerator()
    while true {
        let digits = String(Int.random(in: 0..<10_000, using: &random))
        let code = String(repeating: "0", count: 4 - digits.count) + digits
        if code != old { return code }
    }
}
