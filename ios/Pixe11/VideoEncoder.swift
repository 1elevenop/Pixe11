import CoreMedia
import Foundation
import PhoneCamKit
import VideoToolbox
import os

/// H.264 or HEVC in hardware, one frame in, one frame out: no reordering, a keyframe every 2 s and on request.
///
/// It works on its own queue, so a slow encoder never holds up the caller. When it falls behind, frames are
/// left out before they are encoded: the picture gets less smooth, not late.
/// `onOutput` comes on VideoToolbox's own thread, `onFailure` on the encoder's queue.
///
/// Sendable by hand: `session` and `forceKeyframe` belong to `queue`, `counts` has a lock.
final class VideoEncoder: @unchecked Sendable {
    struct Failure: Error { let status: OSStatus }

    /// What this iPhone can encode.
    static let codecs = ["h264", "hevc"].filter { codec in
        guard let made = try? makeSession(StreamConfig(codec: codec)) else { return codec == "h264" }
        VTCompressionSessionInvalidate(made)
        return true
    }

    /// Frames that wait to go into the encoder; more only add delay. Frames inside it do not count: it may
    /// collect several before the first one comes out.
    private static let maxWaiting = 2

    /// For the log line at the end: it tells a slow camera from a slow encoder.
    private struct Counts {
        var waiting = 0, encoded = 0, leftOut = 0, out = 0, slowestMs = 0
    }

    private let config: StreamConfig
    private let onOutput: (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void
    private let onFailure: (_ error: Failure, _ whileStarting: Bool) -> Void
    private let queue = DispatchQueue(label: "pixe11.encoder", qos: .userInteractive)
    private let log = Logger(subsystem: "pixe11", category: "encoder")
    private let counts = OSAllocatedUnfairLock(initialState: Counts())
    private var session: VTCompressionSession?
    private var forceKeyframe = true

    /// `onFailure` comes at most once, and not after `stop`: this encoder is then of no more use.
    init(_ config: StreamConfig, onOutput: @escaping (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void,
         onFailure: @escaping (_ error: Failure, _ whileStarting: Bool) -> Void) {
        self.config = config
        self.onOutput = onOutput
        self.onFailure = onFailure
        queue.async { self.open() }
    }

    private func open() {
        let made: VTCompressionSession
        do {
            made = try Self.makeSession(config)
        } catch {
            onFailure(error as? Failure ?? Failure(status: -1), true)
            return
        }
        let hevc = config.codec == "hevc"
        let bytesPerSecond = Double(config.bitrateKbps) * 1000 / 8
        let properties: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_ProfileLevel: hevc ? kVTProfileLevel_HEVC_Main_AutoLevel : kVTProfileLevel_H264_High_AutoLevel,
            kVTCompressionPropertyKey_ExpectedFrameRate: config.fps,
            kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: 2,
            kVTCompressionPropertyKey_AverageBitRate: config.bitrateKbps * 1000,
            kVTCompressionPropertyKey_DataRateLimits: [bytesPerSecond * 1.5, 1.0],
            kVTCompressionPropertyKey_ColorPrimaries: kCVImageBufferColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCVImageBufferTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in properties {
            let result = VTSessionSetProperty(made, key: key, value: value as CFTypeRef)
            if result != noErr { log.error("\(key as String, privacy: .public) refused: \(result)") }
        }
        VTCompressionSessionPrepareToEncodeFrames(made)
        session = made
        log.notice("encoder ready: \(self.config.codec, privacy: .public) \(self.config.width)x\(self.config.height) at \(self.config.fps) fps")
    }

    private static func makeSession(_ config: StreamConfig) throws -> VTCompressionSession {
        var made: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: nil, width: Int32(config.width), height: Int32(config.height),
            codecType: config.codec == "hevc" ? kCMVideoCodecType_HEVC : kCMVideoCodecType_H264,
            encoderSpecification: nil, imageBufferAttributes: nil, compressedDataAllocator: nil,
            outputCallback: nil, refcon: nil, compressionSessionOut: &made)
        guard status == noErr, let made else { throw Failure(status: status) }
        return made
    }

    func requestKeyframe() {
        queue.async { self.forceKeyframe = true }
    }

    func encode(_ buffer: CVPixelBuffer, _ time: CMTime) {
        let taken = counts.withLock { counts in
            guard counts.waiting < Self.maxWaiting else {
                counts.leftOut += 1
                return false
            }
            counts.waiting += 1
            return true
        }
        guard taken else { return }
        queue.async { self.encodeNow(buffer, time) }
    }

    /// Ends the work soon, without waiting for it. Output that still comes must be ignored.
    func stop() {
        queue.async { self.close() }
    }

    private func close() {
        guard let session else { return }
        self.session = nil
        VTCompressionSessionInvalidate(session)
        let c = counts.withLock { $0 }
        log.notice("encoder closed: \(self.config.height)p, \(c.encoded) frames in, \(c.out) out, \(c.leftOut) left out, slowest call \(c.slowestMs) ms")
    }

    private func encodeNow(_ buffer: CVPixelBuffer, _ time: CMTime) {
        defer { counts.withLock { $0.waiting -= 1 } }
        guard let session else { return }   // stopped, or it failed
        let options = forceKeyframe ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        let onOutput = onOutput, log = log, counts = counts, hevc = config.codec == "hevc"
        let began = DispatchTime.now().uptimeNanoseconds
        let status = VTCompressionSessionEncodeFrame(
            session, imageBuffer: buffer, presentationTimeStamp: time, duration: .invalid,
            frameProperties: options, infoFlagsOut: nil
        ) { status, _, sample in
            guard status == noErr, let sample else {
                if status != noErr { log.error("frame lost: \(status)") }
                return
            }
            guard let (keyframe, data) = Self.unpack(sample, hevc: hevc) else {
                log.error("the encoder gave a frame that can't be read")
                return
            }
            counts.withLock { $0.out += 1 }
            onOutput(keyframe, Int64((time.seconds * 1_000_000).rounded()), data)
        }
        let ms = Int((DispatchTime.now().uptimeNanoseconds - began) / 1_000_000)
        counts.withLock {
            $0.encoded += 1
            $0.slowestMs = max($0.slowestMs, ms)
        }
        guard status == noErr else {   // iOS can take the encoder away
            log.error("encode failed: \(status)")
            close()
            onFailure(Failure(status: status), false)
            return
        }
        forceKeyframe = false
    }

    private static func unpack(_ sample: CMSampleBuffer, hevc: Bool) -> (Bool, Data)? {
        guard let block = CMSampleBufferGetDataBuffer(sample) else { return nil }
        let count = CMBlockBufferGetDataLength(block)
        guard count > 0 else { return nil }
        var data = Data(count: count)
        let copied = data.withUnsafeMutableBytes {
            CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: count, destination: $0.baseAddress!)
        }
        guard copied == kCMBlockBufferNoErr else { return nil }

        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]]
        let keyframe = !(attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false)
        var sets: [Data] = []
        if keyframe {
            guard let format = CMSampleBufferGetFormatDescription(sample) else { return nil }
            sets = parameterSets(format, hevc: hevc)
            guard sets.count >= (hevc ? 3 : 2) else { return nil }
        }
        return annexB(lengthPrefixed: data, parameterSets: sets).map { (keyframe, $0) }
    }

    /// SPS and PPS; for HEVC the VPS comes first.
    private static func parameterSets(_ format: CMFormatDescription, hevc: Bool) -> [Data] {
        func get(_ index: Int, _ pointer: UnsafeMutablePointer<UnsafePointer<UInt8>?>?, _ size: UnsafeMutablePointer<Int>?,
                 _ count: UnsafeMutablePointer<Int>?) -> OSStatus {
            let read = hevc ? CMVideoFormatDescriptionGetHEVCParameterSetAtIndex : CMVideoFormatDescriptionGetH264ParameterSetAtIndex
            return read(format, index, pointer, size, count, nil)
        }
        var total = 0
        guard get(0, nil, nil, &total) == noErr else { return [] }
        return (0..<total).compactMap { index in
            var pointer: UnsafePointer<UInt8>?, size = 0
            guard get(index, &pointer, &size, nil) == noErr, let pointer else { return nil }
            return Data(bytes: pointer, count: size)
        }
    }
}
