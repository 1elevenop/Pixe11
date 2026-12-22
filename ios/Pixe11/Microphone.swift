import AVFoundation
import os

/// Turns the microphone's own format into the protocol's: s16le, mono, 48 kHz. Use it on one queue.
final class Microphone {
    private let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 48_000, channels: 1, interleaved: true)!
    private let log = Logger(subsystem: "pixe11", category: "microphone")
    private var converter: AVAudioConverter?

    func convert(_ sample: CMSampleBuffer) -> Data? {
        let frames = AVAudioFrameCount(CMSampleBufferGetNumSamples(sample))
        guard frames > 0, let description = CMSampleBufferGetFormatDescription(sample) else { return nil }
        let format = AVAudioFormat(cmAudioFormatDescription: description)
        if converter?.inputFormat != format {
            log.notice("microphone: \(String(describing: format), privacy: .public)")
            converter = AVAudioConverter(from: format, to: target)
        }
        let room = AVAudioFrameCount((Double(frames) * target.sampleRate / format.sampleRate).rounded(.up)) + 64
        guard let converter, let input = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames),
              let output = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: room) else { return nil }
        input.frameLength = frames
        guard CMSampleBufferCopyPCMDataIntoAudioBufferList(sample, at: 0, frameCount: Int32(frames),
                                                           into: input.mutableAudioBufferList) == noErr else { return nil }
        var given = false
        var problem: NSError?
        converter.convert(to: output, error: &problem) { _, status in
            status.pointee = given ? .noDataNow : .haveData
            defer { given = true }
            return given ? nil : input
        }
        if let problem {
            log.error("sound lost: \(problem.localizedDescription, privacy: .public)")
            return nil
        }
        guard output.frameLength > 0, let samples = output.int16ChannelData else { return nil }
        return Data(bytes: samples[0], count: Int(output.frameLength) * 2)
    }
}
