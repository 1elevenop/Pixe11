import Foundation

/// Apple's encoder writes `length:u32 BE | NAL unit`; the protocol wants a start code before each
/// NAL unit, and the parameter sets (SPS, PPS) before each keyframe. Nil when the input is damaged.
public func annexB(lengthPrefixed: Data, parameterSets: [Data]) -> Data? {
    let startCode = Data([0, 0, 0, 1])
    var out = Data(capacity: lengthPrefixed.count + parameterSets.reduce(0) { $0 + $1.count + 4 })
    for set in parameterSets {
        out.append(startCode)
        out.append(set)
    }
    var rest = lengthPrefixed[...]
    guard !rest.isEmpty else { return nil }
    while !rest.isEmpty {
        guard rest.count >= 4 else { return nil }
        let length = rest.prefix(4).reduce(0) { $0 << 8 | Int($1) }
        rest = rest.dropFirst(4)
        guard length > 0, length <= rest.count else { return nil }
        out.append(startCode)
        out.append(rest.prefix(length))
        rest = rest.dropFirst(length)
    }
    return out
}
