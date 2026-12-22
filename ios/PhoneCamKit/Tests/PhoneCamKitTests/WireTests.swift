import XCTest
@testable import PhoneCamKit

let repoRoot = (0..<5).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }

func bytes(hex: String) -> Data {
    var out = Data()
    var i = hex.startIndex
    while i < hex.endIndex {
        let j = hex.index(i, offsetBy: 2)
        out.append(UInt8(hex[i..<j], radix: 16)!)
        i = j
    }
    return out
}

final class WireTests: XCTestCase {
    private struct Vector: Decodable {
        let name: String, type: UInt8, payload_hex: String, frame_hex: String
    }

    func testGoldenVectors() throws {
        let file = repoRoot.appendingPathComponent("protocol/vectors.json")
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: file))
        XCTAssertGreaterThanOrEqual(vectors.count, 4)
        for v in vectors {
            let type = try XCTUnwrap(MsgType(rawValue: v.type)), payload = bytes(hex: v.payload_hex)
            XCTAssertEqual(Wire.frame(type, payload), bytes(hex: v.frame_hex), v.name)
            var parser = FrameParser()
            parser.append(bytes(hex: v.frame_hex))
            let got = try XCTUnwrap(try parser.next(), v.name)
            XCTAssertEqual(got.0, type)
            XCTAssertEqual(got.1, payload)
        }
    }

    func testMediaPayloadsMatchTheVectors() {
        XCTAssertEqual(Wire.video(keyframe: true, ptsUs: 123_456, bytes(hex: "0000000165")),
                       bytes(hex: "01000000000001e2400000000165"))
        XCTAssertEqual(Wire.video(keyframe: false, ptsUs: -1, Data()), bytes(hex: "00ffffffffffffffff"))
        XCTAssertEqual(Wire.audio(ptsUs: 10_000, bytes(hex: "0100ffff7f00")),
                       bytes(hex: "00000000000027100100ffff7f00"))
    }

    func testJSONIsCompactAndKeepsSlashes() {
        XCTAssertEqual(Wire.json(.hello, ["model": "a/b"]), Wire.frame(.hello, Data(#"{"model":"a/b"}"#.utf8)))
    }

    func testParserHandlesSplitAndJoinedFrames() throws {
        let a = Wire.frame(.control, Data("one".utf8)), b = Wire.frame(.authOK, Data())
        var parser = FrameParser(), got: [Data] = []
        for byte in a + b {
            parser.append(Data([byte]))
            while let m = try parser.next() { got.append(m.1) }
        }
        XCTAssertEqual(got, [Data("one".utf8), Data()])

        var joined = FrameParser()
        joined.append((Data([9]) + a + b).dropFirst())   // a slice that does not start at index 0
        XCTAssertEqual(try joined.next()?.0, .control)
        XCTAssertEqual(try joined.next()?.0, .authOK)
        XCTAssertNil(try joined.next())
    }

    func testParserRejects() {
        for type: UInt8 in [0, 10] {
            var p = FrameParser()
            p.append(Data([type, 0, 0, 0, 0]))
            XCTAssertThrowsError(try p.next()) { XCTAssertEqual($0 as? WireError, .unknownType(type)) }
        }
        var huge = FrameParser()
        huge.append(Data([2, 0xFF, 0xFF, 0xFF, 0xFF]))
        XCTAssertThrowsError(try huge.next()) { XCTAssertEqual($0 as? WireError, .tooLarge(0xFFFF_FFFF)) }

        var capped = FrameParser(maxPayload: 1024)
        capped.append(Wire.frame(.auth, Data(count: 1024)))
        XCTAssertEqual(try capped.next()?.1.count, 1024)
        capped.append(Wire.frame(.auth, Data(count: 1025)).prefix(5))
        XCTAssertThrowsError(try capped.next()) { XCTAssertEqual($0 as? WireError, .tooLarge(1025)) }
    }
}
