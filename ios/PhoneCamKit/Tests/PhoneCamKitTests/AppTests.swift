import XCTest
@testable import PhoneCamKit

final class AppTests: XCTestCase {
    func testNoticePriority() {
        XCTAssertNil(notice(for: []))
        XCTAssertEqual(notice(for: [.noWiFi, .cameraDenied]), notice(for: [.cameraDenied]))
        XCTAssertEqual(notice(for: Set(Problem.allCases)), notice(for: [.cameraDenied]))
        XCTAssertEqual(notice(for: [.cameraInterrupted, .localNetworkDenied]), notice(for: [.localNetworkDenied]))
        XCTAssertEqual(notice(for: [.noWiFi, .cameraFailed, .cameraInterrupted]), notice(for: [.cameraFailed]))
        XCTAssertEqual(Problem.allCases.filter { notice(for: [$0])!.opensSettings }, [.cameraDenied, .localNetworkDenied, .micDenied])
        XCTAssertEqual(notice(for: [.micDenied, .micInterrupted]), notice(for: [.micDenied]))
        XCTAssertEqual(notice(for: [.micDenied, .cameraInterrupted]), notice(for: [.cameraInterrupted]))
        XCTAssertEqual(Set(Problem.allCases.map { notice(for: [$0])!.text }).count, Problem.allCases.count)
    }

    /// The root VERSION file is the one source; Xcode needs its own copy.
    func testVersionMatches() throws {
        let version = try String(contentsOf: repoRoot.appendingPathComponent("VERSION"), encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = version.split(separator: ".").compactMap { Int($0) }
        XCTAssertEqual(parts.count, 3)
        let config = try String(contentsOf: repoRoot.appendingPathComponent("ios/Config/Version.xcconfig"), encoding: .utf8)
        let lines = config.split(separator: "\n").map(String.init)
        XCTAssertTrue(lines.contains("MARKETING_VERSION = \(version)"), "set it to \(version)")
        let code = parts[0] * 10_000 + parts[1] * 100 + parts[2]
        XCTAssertTrue(lines.contains("CURRENT_PROJECT_VERSION = \(code)"), "set it to \(code)")
    }
}
