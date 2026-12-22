import XCTest
@testable import PhoneCamKit

final class MessagesTests: XCTestCase {
    private let sizes = [SizeCap(width: 1920, height: 1080, maxFps: 30)]

    private func assertJSON(_ object: [String: Any], _ expected: String, line: UInt = #line) throws {
        let want = try JSONSerialization.jsonObject(with: Data(expected.utf8))
        XCTAssertEqual(object as NSDictionary, want as? NSDictionary, line: line)
        XCTAssertTrue(JSONSerialization.isValidJSONObject(object), line: line)
    }

    func testConfigJSON() throws {
        try assertJSON(StreamConfig().json(camera: "abc"), """
            {"codec":"h264","width":1920,"height":1080,"fps":30,"bitrate_kbps":16000,"camera":"abc"}
            """)
    }

    func testMergeTakesWhatIsThereAndKeepsTheRest() {
        let merged = StreamConfig().merged(["cmd": "stream", "width": 1280, "height": 720, "bitrate_kbps": 8000])
        XCTAssertEqual(merged, StreamConfig(width: 1280, height: 720, fps: 30, bitrateKbps: 8000, codec: "h264"))
        XCTAssertEqual(StreamConfig().merged(["width": "1280", "fps": NSNull(), "codec": 7]), StreamConfig())
    }

    func testUnsupportedStreamIsRejected() {
        func problem(_ change: (inout StreamConfig) -> Void) -> String? {
            var c = StreamConfig()
            change(&c)
            return c.problem(sizes: ["h264": sizes])
        }
        XCTAssertNil(problem { _ in })
        XCTAssertNil(problem { $0.bitrateKbps = 4000 })
        XCTAssertNil(problem { $0.bitrateKbps = 50_000 })
        XCTAssertNotNil(problem { $0.width = 3840; $0.height = 2160 })
        XCTAssertNotNil(problem { $0.fps = 60 })
        XCTAssertNotNil(problem { $0.fps = 0 })
        XCTAssertNotNil(problem { $0.codec = "hevc" })
        XCTAssertNotNil(problem { $0.bitrateKbps = 3999 })
        XCTAssertNotNil(problem { $0.bitrateKbps = 50_001 })
    }

    func testHello() throws {
        let camera = CameraCaps(id: "abc", facing: "back", label: "Back", sizes: ["h264": sizes])
        try assertJSON(helloJSON(cameras: [camera], codecs: ["h264"]), """
            {"codecs":["h264"],"cameras":[{"id":"abc","facing":"back","label":"Back",
             "sizes":[[1920,1080,30]],"codec_sizes":{"h264":[[1920,1080,30]]},
             "zoom":[1,1],"torch":false,"ois":false,"eis":false,"iso":null,"shutter_ns":null,
             "focus_min_diopters":null,"ev":[0,0],"ev_step":0,"manual_wb":false}]}
            """)
    }

    func testStatus() throws {
        var s = Status(battery: 80, charging: true, fps: 29.5, bitrateKbps: 15_800, hot: false,
                       rotation: nil, audio: true, video: true)
        try assertJSON(s.json(), #"{"battery":80,"charging":true,"fps":29.5,"bitrate_kbps":15800}"#)
        s.hot = true; s.rotation = 90; s.audio = false; s.video = false
        try assertJSON(s.json(), """
            {"battery":80,"charging":true,"fps":29.5,"bitrate_kbps":15800,
             "hot":true,"rotation":90,"audio":false,"video":false}
            """)
        s.rotation = 45
        XCTAssertNil(s.json()["rotation"])
    }

    func testAnnexB() {
        let two = bytes(hex: "00000002" + "4101" + "00000001" + "42")
        XCTAssertEqual(annexB(lengthPrefixed: two, parameterSets: []), bytes(hex: "000000014101" + "0000000142"))
        XCTAssertEqual(annexB(lengthPrefixed: bytes(hex: "0000000165"), parameterSets: [bytes(hex: "67aa"), bytes(hex: "68bb")]),
                       bytes(hex: "0000000167aa" + "0000000168bb" + "0000000165"))
        XCTAssertEqual(annexB(lengthPrefixed: (Data([9]) + two).dropFirst(), parameterSets: [])?.count, 11)
    }

    func testDamagedAnnexBInputGivesNothing() {
        for hex in ["", "000000036501", "ffffffff65", "000000016500", "00000001650000", "0000000165000000", "00000000"] {
            XCTAssertNil(annexB(lengthPrefixed: bytes(hex: hex), parameterSets: []), hex)
        }
    }
}
