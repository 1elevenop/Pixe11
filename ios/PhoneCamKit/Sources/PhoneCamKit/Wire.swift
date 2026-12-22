import Foundation

/// PhoneCam wire protocol (protocol.md): frame = type:u8 | len:u32 BE | payload.
/// Must stay byte-identical to pc/phonecam/protocol.py and the Android app's Protocol.kt.
public enum MsgType: UInt8 {
    case hello = 1, auth, authOK, authFail, video, audio, control, status, config
}

public enum WireError: Error, Equatable {
    case unknownType(UInt8), tooLarge(Int)
}

public enum Wire {
    public static let maxPayload = 8 * 1024 * 1024
    static let headerSize = 5

    public static func frame(_ type: MsgType, _ payload: Data) -> Data {
        precondition(payload.count <= maxPayload)
        var out = Data(capacity: headerSize + payload.count)
        out.append(type.rawValue)
        out.appendBigEndian(UInt32(payload.count))
        out.append(payload)
        return out
    }

    public static func json(_ type: MsgType, _ object: [String: Any]) -> Data {
        // Only this app's own dictionaries come here, so a failure is a programming error.
        frame(type, try! JSONSerialization.data(withJSONObject: object, options: [.withoutEscapingSlashes]))
    }

    /// VIDEO payload: flags:u8 (bit0 keyframe) | pts_us:i64 BE | Annex-B.
    public static func video(keyframe: Bool, ptsUs: Int64, _ annexB: Data) -> Data {
        var out = Data(capacity: 9 + annexB.count)
        out.append(keyframe ? 1 : 0)
        out.appendBigEndian(ptsUs)
        out.append(annexB)
        return out
    }

    /// AUDIO payload: pts_us:i64 BE | PCM s16le.
    public static func audio(ptsUs: Int64, _ pcm: Data) -> Data {
        var out = Data(capacity: 8 + pcm.count)
        out.appendBigEndian(ptsUs)
        out.append(pcm)
        return out
    }
}

extension Data {
    mutating func appendBigEndian<T: FixedWidthInteger>(_ value: T) {
        for shift in stride(from: T.bitWidth - 8, through: 0, by: -8) {
            append(UInt8(truncatingIfNeeded: value >> shift))
        }
    }
}

/// Incremental parser: bytes go in as they arrive, whole messages come out.
/// Rejects a bad type or length from the header alone, before the payload arrives.
public struct FrameParser {
    public var maxPayload: Int
    private var buffer = Data()

    public init(maxPayload: Int = Wire.maxPayload) {
        self.maxPayload = maxPayload
    }

    public mutating func append(_ data: Data) {
        buffer.append(data)
    }

    public mutating func next() throws -> (MsgType, Data)? {
        guard buffer.count >= Wire.headerSize else { return nil }
        let start = buffer.startIndex
        guard let type = MsgType(rawValue: buffer[start]) else { throw WireError.unknownType(buffer[start]) }
        let length = buffer[(start + 1)..<(start + Wire.headerSize)].reduce(0) { $0 << 8 | Int($1) }
        guard length <= maxPayload else { throw WireError.tooLarge(length) }
        guard buffer.count >= Wire.headerSize + length else { return nil }
        let bodyStart = start + Wire.headerSize
        let payload = Data(buffer[bodyStart..<(bodyStart + length)])
        buffer = Data(buffer[(bodyStart + length)...])
        return (type, payload)
    }
}
