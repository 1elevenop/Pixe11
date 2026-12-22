#if targetEnvironment(simulator)
import CoreMedia
import CoreVideo
import Foundation

/// The simulator has no camera: a test picture and a 440 Hz tone take the place of the lenses and the
/// microphone, so that everything after them can be tested without an iPhone (ios/tools/simulator_test.sh).
/// Colour bars (white, yellow, cyan, green, magenta, red, blue, black) with a moving white block; the
/// front lens has them in the other order.
final class SimulatorCamera {
    /// 75 % BT.709 bars, video range: Y, Cb, Cr.
    private static let bars: [(UInt8, UInt8, UInt8)] = [
        (180, 128, 128), (168, 44, 136), (145, 147, 44), (133, 63, 52),
        (63, 193, 204), (51, 109, 212), (28, 212, 120), (16, 128, 128),
    ]
    private let queue = DispatchQueue(label: "pixe11.simulator", qos: .userInteractive)
    private var plan: CameraController.Plan?
    private var picture: DispatchSourceTimer?, tone: DispatchSourceTimer?
    private var count = 0

    func run(_ plan: CameraController.Plan?, frame: @escaping (CVPixelBuffer, CMTime) -> Void,
             sound: @escaping (_ ptsUs: Int64, _ pcm: Data) -> Void) {
        queue.sync {
            guard plan != self.plan else { return }
            self.plan = plan
            picture?.cancel()
            tone?.cancel()
            (picture, tone) = (nil, nil)
            guard let plan else { return }
            if plan.sending.video {
                picture = repeating(1.0 / Double(plan.config.fps)) { [weak self] in
                    guard let self, let buffer = draw(plan) else { return }
                    count += 1
                    frame(buffer, CMClockGetTime(CMClockGetHostTimeClock()))
                }
            }
            if plan.sending.audio {
                let start = CMClockGetTime(CMClockGetHostTimeClock()).seconds
                var sent = 0
                tone = repeating(0.02) {
                    let due = Int((CMClockGetTime(CMClockGetHostTimeClock()).seconds - start) * 48_000)
                    guard due > sent else { return }
                    let samples = (sent..<due).map { Int16(8000 * sin(2 * .pi * 440 * Double($0) / 48_000)).littleEndian }
                    sound(Int64((start + Double(sent) / 48_000) * 1_000_000), samples.withUnsafeBytes { Data($0) })
                    sent = due
                }
            }
        }
    }

    private func repeating(_ seconds: Double, _ work: @escaping () -> Void) -> DispatchSourceTimer {
        let timer = DispatchSource.makeTimerSource(flags: .strict, queue: queue)
        timer.schedule(deadline: .now(), repeating: seconds)
        timer.setEventHandler(handler: work)
        timer.resume()
        return timer
    }

    private func draw(_ plan: CameraController.Plan) -> CVPixelBuffer? {
        let width = plan.config.width, height = plan.config.height
        let bars = plan.lens == "simulator" ? Self.bars : Self.bars.reversed()
        var made: CVPixelBuffer?
        CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary] as CFDictionary, &made)
        guard let buffer = made, CVPixelBufferLockBaseAddress(buffer, []) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        guard let luma = CVPixelBufferGetBaseAddressOfPlane(buffer, 0),
              let chroma = CVPixelBufferGetBaseAddressOfPlane(buffer, 1) else { return nil }
        var yRow = [UInt8](repeating: 0, count: width), cRow = yRow
        for x in 0..<width { yRow[x] = bars[x * 8 / width].0 }
        for x in stride(from: 0, to: width, by: 2) {
            (cRow[x], cRow[x + 1]) = (bars[x * 8 / width].1, bars[x * 8 / width].2)
        }
        let block = height / 7
        let left = count * 16 % (width - block)
        for y in 0..<height {
            let row = luma + y * CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
            memcpy(row, yRow, width)
            if abs(y - height / 2) < block / 2 { memset(row + left, 235, block) }
        }
        for y in 0..<(height / 2) {
            memcpy(chroma + y * CVPixelBufferGetBytesPerRowOfPlane(buffer, 1), cRow, width)
        }
        return buffer
    }
}
#endif
