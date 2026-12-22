import CoreMedia
import Foundation
import PhoneCamKit
import VideoToolbox
import os

/// H.264 in hardware, one frame in, one frame out: no reordering, a keyframe every 2 s and on request.
///
/// Not thread-safe: use it on one queue. `onOutput` comes on VideoToolbox's own thread.
final class VideoEncoder {
    struct Failure: Error { let status: OSStatus }

    private var session: VTCompressionSession?
    private let onOutput: (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void
    private let log = Logger(subsystem: "pixe11", category: "encoder")
    private var forceKeyframe = true

    init(_ config: StreamConfig, onOutput: @escaping (_ keyframe: Bool, _ ptsUs: Int64, _ annexB: Data) -> Void) throws {
        self.onOutput = onOutput
        var made: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: nil, width: Int32(config.width), height: Int32(config.height), codecType: kCMVideoCodecType_H264,
            encoderSpecification: nil, imageBufferAttributes: nil, compressedDataAllocator: nil,
            outputCallback: nil, refcon: nil, compressionSessionOut: &made)
        guard status == noErr, let made else { throw Failure(status: status) }
        let bytesPerSecond = Double(config.bitrateKbps) * 1000 / 8
        let properties: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_ProfileLevel: kVTProfileLevel_H264_High_AutoLevel,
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

    deinit { stop() }

    func requestKeyframe() {
        forceKeyframe = true
    }

    /// False when the encoder no longer works (iOS can take it away): make a new one.
    func encode(_ buffer: CVPixelBuffer, _ time: CMTime) -> Bool {
        guard let session else { return false }
        let options = forceKeyframe ? [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary : nil
        let onOutput = onOutput, log = log
        let status = VTCompressionSessionEncodeFrame(
            session, imageBuffer: buffer, presentationTimeStamp: time, duration: .invalid,
            frameProperties: options, infoFlagsOut: nil
        ) { status, _, sample in
            guard status == noErr, let sample else {
                if status != noErr { log.error("frame lost: \(status)") }
                return
            }
            guard let (keyframe, data) = Self.unpack(sample) else {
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

    private static func unpack(_ sample: CMSampleBuffer) -> (Bool, Data)? {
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
            sets = parameterSets(format)
            guard sets.count >= 2 else { return nil }
        }
        return annexB(lengthPrefixed: data, parameterSets: sets).map { (keyframe, $0) }
    }

    /// SPS, then PPS.
    private static func parameterSets(_ format: CMFormatDescription) -> [Data] {
        var total = 0
        CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
            format, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil,
            parameterSetCountOut: &total, nalUnitHeaderLengthOut: nil)
        return (0..<total).compactMap { index in
            var pointer: UnsafePointer<UInt8>?, size = 0
            let status = CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                format, parameterSetIndex: index, parameterSetPointerOut: &pointer, parameterSetSizeOut: &size,
                parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil)
            guard status == noErr, let pointer else { return nil }
            return Data(bytes: pointer, count: size)
        }
    }
}
