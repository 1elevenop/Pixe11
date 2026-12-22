#if targetEnvironment(simulator)
import CoreMedia
import CoreVideo
import Foundation

/// The simulator has no camera: a 1080p30 test picture takes its place, so that the encoder, the
/// network and the PC app can be tested without an iPhone (ios/tools/simulator_test.sh).
/// Colour bars (white, yellow, cyan, green, magenta, red, blue, black) with a moving white block.
final class SimulatorCamera {
    private static let width = 1920, height = 1080
    /// 75 % BT.709 bars, video range: Y, Cb, Cr.
    private static let bars: [(UInt8, UInt8, UInt8)] = [
        (180, 128, 128), (168, 44, 136), (145, 147, 44), (133, 63, 52),
        (63, 193, 204), (51, 109, 212), (28, 212, 120), (16, 128, 128),
    ]
    private var timer: DispatchSourceTimer?
    private var count = 0

    func start(on queue: DispatchQueue, frame: @escaping (CVPixelBuffer, CMTime) -> Void) {
        stop()
        let timer = DispatchSource.makeTimerSource(flags: .strict, queue: queue)
        timer.schedule(deadline: .now(), repeating: 1.0 / 30)
        timer.setEventHandler { [weak self] in
            guard let self, let picture = draw() else { return }
            count += 1
            frame(picture, CMClockGetTime(CMClockGetHostTimeClock()))
        }
        timer.resume()
        self.timer = timer
    }

    func stop() {
        timer?.cancel()
        timer = nil
    }

    private func draw() -> CVPixelBuffer? {
        var made: CVPixelBuffer?
        CVPixelBufferCreate(nil, Self.width, Self.height, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary] as CFDictionary, &made)
        guard let buffer = made, CVPixelBufferLockBaseAddress(buffer, []) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        guard let luma = CVPixelBufferGetBaseAddressOfPlane(buffer, 0),
              let chroma = CVPixelBufferGetBaseAddressOfPlane(buffer, 1) else { return nil }
        var yRow = [UInt8](repeating: 0, count: Self.width), cRow = yRow
        for x in 0..<Self.width { yRow[x] = Self.bars[x * 8 / Self.width].0 }
        for x in stride(from: 0, to: Self.width, by: 2) {
            (cRow[x], cRow[x + 1]) = (Self.bars[x * 8 / Self.width].1, Self.bars[x * 8 / Self.width].2)
        }
        let left = count * 16 % (Self.width - 160)
        for y in 0..<Self.height {
            let row = luma + y * CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
            memcpy(row, yRow, Self.width)
            if (460..<620).contains(y) { memset(row + left, 235, 160) }
        }
        for y in 0..<(Self.height / 2) {
            memcpy(chroma + y * CVPixelBufferGetBytesPerRowOfPlane(buffer, 1), cRow, Self.width)
        }
        return buffer
    }
}
#endif
