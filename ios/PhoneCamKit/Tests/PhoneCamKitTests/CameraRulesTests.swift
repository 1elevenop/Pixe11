import XCTest
@testable import PhoneCamKit

/// Most cases are those of the Android app's ControlHandlerTest.kt.
final class CameraRulesTests: XCTestCase {
    private let full = [SizeCap(width: 1920, height: 1080, maxFps: 60)]
    private lazy var back = CameraCaps(
        id: "0", facing: "back", label: "Back", sizes: ["h264": full], zoom: 1...8, torch: true, stabilization: true,
        manualWb: true, focusPoint: true, iso: 100...3200, shutterNs: 100_000...33_333_333, focusMinDiopters: 10, ev: -9...9)
    private lazy var front = CameraCaps(id: "1", facing: "front", label: "Front", sizes: ["h264": full], zoom: 1...4)

    private var pushed: [CameraSettings] = []
    private var restarts: [(StreamConfig, String)] = []
    private var config = StreamConfig()
    private var accept = true

    private func handler(_ caps: CameraCaps? = nil) -> ControlHandler {
        ControlHandler(caps: caps ?? back,
                       lookup: { [unowned self] id in [back, front].first { $0.id == id } },
                       config: { [unowned self] in config },
                       onSettings: { [unowned self] in pushed.append($0) },
                       restart: { [unowned self] in restarts.append(($0, $1)); return accept })
    }

    /// Through real JSON, as from the PC.
    private func send(_ h: ControlHandler, _ json: String, line: UInt = #line) {
        guard let message = (try? JSONSerialization.jsonObject(with: Data(json.utf8))) as? [String: Any] else {
            return XCTFail("bad JSON in the test", line: line)
        }
        h.handle(message)
    }

    func testZoomClampedToRange() {
        let h = handler()
        send(h, #"{"cmd":"zoom","ratio":20}"#)
        XCTAssertEqual(h.settings.zoom, 8)
        send(h, #"{"cmd":"zoom","ratio":0.1}"#)
        XCTAssertEqual(h.settings.zoom, 1)
        send(h, #"{"cmd":"zoom","ratio":2.5}"#)
        XCTAssertEqual(pushed.last?.zoom, 2.5)
    }

    func testIsoNullRestoresAutoExposure() {
        let h = handler()
        send(h, #"{"cmd":"iso","value":99999}"#)
        XCTAssertEqual(h.settings.iso, 3200)
        send(h, #"{"cmd":"iso","value":null}"#)
        XCTAssertNil(h.settings.iso)
        XCTAssertEqual(pushed.count, 2)
    }

    func testManualExposureKeepsTheOtherValue() {
        func manual(_ s: CameraSettings, fps: Int = 30, lastIso: Int = 200) -> ManualExposure? {
            manualExposure(s, lastIso: lastIso, lastShutterSeconds: 0.008, fps: fps, caps: back)
        }
        var s = CameraSettings()
        XCTAssertNil(manual(s))
        s.iso = 400
        XCTAssertEqual(manual(s), ManualExposure(iso: 400, shutterNs: 8_000_000))
        s.iso = nil
        s.shutterNs = 30_000_000
        XCTAssertEqual(manual(s), ManualExposure(iso: 200, shutterNs: 30_000_000))
        XCTAssertEqual(manual(s, fps: 60), ManualExposure(iso: 200, shutterNs: 16_666_666))   // at most one frame
        XCTAssertEqual(manual(s, lastIso: 20)?.iso, 100)   // another format may have another range
        XCTAssertNil(manualExposure(s, lastIso: 80, lastShutterSeconds: 0.001, fps: 30, caps: front))
    }

    func testFocusNullRestoresAutofocus() {
        let h = handler()
        send(h, #"{"cmd":"focus_distance","diopters":50}"#)
        XCTAssertEqual(h.settings.focusDiopters, 10)
        send(h, #"{"cmd":"focus_point","x":0.5,"y":0.5}"#)
        send(h, #"{"cmd":"focus_distance","diopters":null}"#)
        XCTAssertNil(h.settings.focusDiopters)
        XCTAssertNil(h.settings.focusPoint)
    }

    func testFocusPointClampedToUnitSquare() {
        let h = handler()
        send(h, #"{"cmd":"focus_point","x":1.7,"y":-0.2}"#)
        XCTAssertEqual(h.settings.focusPoint, FocusPoint(x: 1, y: 0))
        send(h, #"{"cmd":"focus_point","x":1,"y":0}"#)   // the same place again: focus again
        XCTAssertEqual(h.settings.focusTap, 2)
        XCTAssertEqual(pushed.count, 2)
    }

    func testWhiteBalance() {
        let h = handler()
        send(h, #"{"cmd":"wb","mode":"manual"}"#)
        XCTAssertEqual(h.settings.kelvin, 5500)
        send(h, #"{"cmd":"wb","mode":"manual","kelvin":500}"#)
        XCTAssertEqual(h.settings.kelvin, 2000)
        send(h, #"{"cmd":"wb","mode":"manual","kelvin":15000}"#)
        send(h, #"{"cmd":"wb","mode":"manual"}"#)
        XCTAssertEqual(h.settings.kelvin, 10_000)   // no kelvin: the last one stays
        send(h, #"{"cmd":"wb","mode":"cloudy"}"#)
        XCTAssertEqual(h.settings.wb, "cloudy")
        XCTAssertNil(h.settings.kelvin)

        let plain = handler(front)
        send(plain, #"{"cmd":"wb","mode":"manual","kelvin":4000}"#)
        send(plain, #"{"cmd":"wb","mode":"daylight"}"#)   // a preset needs manual white balance too on an iPhone
        XCTAssertEqual(plain.settings, CameraSettings())
        XCTAssertEqual(["daylight", "cloudy", "incandescent", "fluorescent", "auto"].map(presetKelvin), [5500, 6500, 3000, 4000, nil])
    }

    func testStreamCommandRestartsWithNewConfig() {
        let h = handler()
        send(h, #"{"cmd":"zoom","ratio":2}"#)
        send(h, #"{"cmd":"stream","width":1280,"height":720,"fps":60,"bitrate_kbps":8000,"codec":"hevc"}"#)
        XCTAssertEqual(restarts.map(\.0), [StreamConfig(width: 1280, height: 720, fps: 60, bitrateKbps: 8000, codec: "hevc")])
        XCTAssertEqual(restarts.map(\.1), ["0"])
        XCTAssertEqual(h.settings.zoom, 2)
    }

    func testSwitchCameraRestartsWithSameStreamConfig() {
        config = StreamConfig(width: 1280, height: 720, bitrateKbps: 8000)
        let h = handler()
        send(h, #"{"cmd":"torch","on":true}"#)
        pushed = []
        send(h, #"{"cmd":"switch_camera","id":"1"}"#)
        XCTAssertEqual(restarts.map(\.0), [config])
        XCTAssertEqual(h.caps.id, "1")
        XCTAssertEqual(pushed, [CameraSettings()])   // before the restart
        send(h, #"{"cmd":"zoom","ratio":6}"#)
        XCTAssertEqual(h.settings.zoom, 4)           // clamped to the new lens
        restarts = []
        send(h, #"{"cmd":"switch_camera","id":"9"}"#)
        send(h, #"{"cmd":"switch_camera","id":"1"}"#)
        XCTAssertTrue(restarts.isEmpty)
    }

    func testRejectedSwitchKeepsCameraAndSettings() {
        let h = handler()
        send(h, #"{"cmd":"torch","on":true}"#)
        accept = false
        send(h, #"{"cmd":"switch_camera","id":"1"}"#)
        XCTAssertEqual(h.caps.id, "0")
        XCTAssertTrue(h.settings.torch)
        XCTAssertEqual(pushed.last?.torch, true)
    }

    func testBadValuesAreIgnored() {
        let h = handler()
        for json in [#"{"cmd":"selfdestruct"}"#, #"{"nocmd":1}"#, "{}", #"{"cmd":7}"#, #"{"cmd":"mic","on":false}"#,
                     #"{"cmd":"keyframe"}"#, #"{"cmd":"torch"}"#, #"{"cmd":"torch","on":1}"#, #"{"cmd":"iso","value":"high"}"#,
                     #"{"cmd":"iso","value":true}"#, #"{"cmd":"zoom","ratio":"2"}"#, #"{"cmd":"zoom"}"#,
                     #"{"cmd":"focus_point","x":0.5}"#, #"{"cmd":"wb","mode":"purple"}"#, #"{"cmd":"wb"}"#,
                     #"{"cmd":"exposure_comp","index":null}"#, #"{"cmd":"switch_camera"}"#] {
            send(h, json)
            XCTAssertEqual(h.settings, CameraSettings(), json)
        }
        XCTAssertTrue(pushed.isEmpty)
        XCTAssertTrue(restarts.isEmpty)
        send(h, #"{"cmd":"shutter","ns":1e300}"#)   // far outside Int64: clamped, no crash
        XCTAssertEqual(h.settings.shutterNs, 33_333_333)
        send(h, #"{"cmd":"exposure_comp","index":-1e300}"#)
        XCTAssertEqual(h.settings.ev, -9)
    }

    func testCommandsForMissingCapabilitiesAreIgnored() {
        let h = handler(front)
        for json in [#"{"cmd":"torch","on":true}"#, #"{"cmd":"iso","value":400}"#, #"{"cmd":"shutter","ns":1000000}"#,
                     #"{"cmd":"focus_distance","diopters":2}"#, #"{"cmd":"focus_point","x":0.5,"y":0.5}"#,
                     #"{"cmd":"stabilization","on":true}"#, #"{"cmd":"exposure_comp","index":3}"#] {
            send(h, json)
        }
        XCTAssertEqual(h.settings, CameraSettings())
        XCTAssertTrue(pushed.isEmpty)
    }

    func testLocksEvAndStabilization() {
        let h = handler()
        send(h, #"{"cmd":"ae_lock","on":true}"#)
        send(h, #"{"cmd":"exposure_comp","index":-40}"#)
        send(h, #"{"cmd":"stabilization","on":true}"#)
        send(h, #"{"cmd":"shutter","ns":1}"#)
        XCTAssertTrue(h.settings.aeLock)
        XCTAssertEqual(h.settings.ev, -9)
        XCTAssertTrue(h.settings.stabilization)
        XCTAssertEqual(h.settings.shutterNs, 100_000)
        send(h, #"{"cmd":"focus_point","x":0.5,"y":0.5}"#)
        send(h, #"{"cmd":"af_lock","on":true}"#)
        XCTAssertTrue(h.settings.afLock)
        XCTAssertNotNil(h.settings.focusPoint)
        send(h, #"{"cmd":"af_lock","on":false}"#)
        XCTAssertNil(h.settings.focusPoint)
        let count = pushed.count
        send(h, #"{"cmd":"af_lock","on":false}"#)   // no change, no push
        XCTAssertEqual(pushed.count, count)
    }

    func testResetGoesBackToDefaults() {
        let h = handler(front)
        send(h, #"{"cmd":"zoom","ratio":3}"#)
        pushed = []
        h.reset(to: back)
        h.reset(to: back)   // pushed again even when nothing changed: the camera may differ
        XCTAssertEqual(h.caps.id, "0")
        XCTAssertEqual(pushed, [CameraSettings(), CameraSettings()])
        XCTAssertTrue(restarts.isEmpty)
        send(h, #"{"cmd":"torch","on":true}"#)
        XCTAssertTrue(h.settings.torch)
    }

    func testTorchGoesOutWhenThePCLeaves() {
        let h = handler()
        h.torchOff()
        XCTAssertTrue(pushed.isEmpty)
        send(h, #"{"cmd":"torch","on":true}"#)
        send(h, #"{"cmd":"zoom","ratio":2}"#)
        h.torchOff()
        XCTAssertEqual(pushed.last?.torch, false)
        XCTAssertEqual(h.settings.zoom, 2)
    }

    func testLastShutterMayBeUnknown() {
        var s = CameraSettings()
        s.iso = 400
        XCTAssertEqual(manualExposure(s, lastIso: 200, lastShutterSeconds: .nan, fps: 30, caps: back)?.shutterNs, 16_666_666)
        XCTAssertEqual(manualExposure(s, lastIso: 200, lastShutterSeconds: 0.01, fps: 30, caps: back)?.shutterNs, 10_000_000)
        XCTAssertEqual(manualExposure(s, lastIso: 200, lastShutterSeconds: .infinity, fps: 60, caps: back)?.shutterNs, 8_333_333)
    }

    func testLensLabels() {
        XCTAssertEqual(lensLabel(facing: "back", fieldOfView: 106, wideFieldOfView: 74), "Ultrawide 0.6×")
        XCTAssertEqual(lensLabel(facing: "back", fieldOfView: 74, wideFieldOfView: 74), "Back")
        XCTAssertEqual(lensLabel(facing: "back", fieldOfView: 28, wideFieldOfView: 74), "Tele 3×")
        XCTAssertEqual(lensLabel(facing: "back", fieldOfView: 33.5, wideFieldOfView: 74), "Tele 2.5×")
        XCTAssertEqual(lensLabel(facing: "front", fieldOfView: 60, wideFieldOfView: 74), "Front")
    }

    func testLensPosition() {
        XCTAssertEqual([0, 10, 5, 50, -1].map { focusPosition(diopters: $0, minDiopters: 10) }, [1, 0, 0.5, 0, 1])
        XCTAssertEqual(focusPosition(diopters: 1, minDiopters: 0), 1)
    }

    func testHelloMatchesProtocol() throws {
        var lens = back
        lens.sizes = ["h264": full, "hevc": [SizeCap(width: 3840, height: 2160, maxFps: 60), SizeCap(width: 1920, height: 1080, maxFps: 30)]]
        let hello = helloJSON(cameras: [lens, front], codecs: ["h264", "hevc"])
        XCTAssertTrue(JSONSerialization.isValidJSONObject(hello))
        let cameras = try XCTUnwrap(hello["cameras"] as? [[String: Any]])
        let want = """
            {"id":"0","facing":"back","label":"Back","sizes":[[3840,2160,60],[1920,1080,60]],
             "codec_sizes":{"h264":[[1920,1080,60]],"hevc":[[3840,2160,60],[1920,1080,30]]},
             "zoom":[1,8],"torch":true,"ois":false,"eis":true,"iso":[100,3200],"shutter_ns":[100000,33333333],
             "focus_min_diopters":10,"ev":[-9,9],"manual_wb":true}
            """
        var first = cameras[0]
        XCTAssertEqual(try XCTUnwrap(first.removeValue(forKey: "ev_step") as? Double), 1.0 / 3, accuracy: 1e-9)
        XCTAssertEqual(first as NSDictionary, try JSONSerialization.jsonObject(with: Data(want.utf8)) as? NSDictionary)
        XCTAssertEqual(cameras[1]["iso"] as? NSNull, NSNull())
        XCTAssertEqual(cameras[1]["ev_step"] as? Double, 0)
        XCTAssertEqual(cameras[1]["codec_sizes"] as? NSDictionary, ["h264": [[1920, 1080, 60]]])
    }
}
