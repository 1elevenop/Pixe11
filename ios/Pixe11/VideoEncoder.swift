import CoreMedia
import Foundation
import PhoneCamKit
import VideoToolbox
import os

/// H.264 or HEVC in hardware, one frame in, one frame out: no reordering, a keyframe every 2 s and on request.
///
/// Not thread-safe: use it on one queue. `onOutput` comes on VideoToolbox's own thread.
final class VideoEncoder {
    struct Failure: Error { let status: OSStatus }

    /// What this iPhone can encode.
    static let codecs = ["h264", "hevc"].filter { codec in
        guard let made = try? makeSession(StreamConfig(codec: codec)) else { return codec == "h264" }
        VTCompressionSessionInvalidate(made)
        return true
    }

    private let hevc: Bool
    private var session: VTCompressionSession?
    private let onOutput: (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void
    private let log = Logger(subsystem: "pixe11", category: "encoder")
    private var forceKeyframe = true

    init(_ config: StreamConfig, onOutput: @escaping (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void) throws {
        self.onOutput = onOutput
        hevc = config.codec == "hevc"
        let made = try Self.makeSession(config)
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

    deinit { stop() }

    func requestKeyframe() {
        forceKeyframe = true
    }

    /// False when the encoder no longer works (iOS can take it away): make a new one.
    func encode(_ buffer: CVPixelBuffer, _ time: CMTime) -> Bool {
        guard let session else { return false }
        let options = forceKeyframe ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        let onOutput = onOutput, log = log, hevc = hevc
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
            onOutput(keyframe, Int64((time.seconds * 1_000_000).rounded()), data)
        }
        guard status == noErr else {
            log.error("encode failed: \(status)")
            return false
        }
        forceKeyframe = false
        return true
    }

    /// No output after it returns.
    func stop() {
        guard let session else { return }
        self.session = nil
        VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
        VTCompressionSessionInvalidate(session)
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
