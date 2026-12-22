import Foundation

/// What can stop the phone from streaming, the most important first.
public enum Problem: CaseIterable {
    case cameraDenied, localNetworkDenied, portInUse, cameraFailed, cameraInterrupted, noWiFi,
         micDenied, micInterrupted
}

public struct Notice: Equatable {
    public let text: String
    public let opensSettings: Bool
}

/// The one problem the screen shows, or nil when all is well.
public func notice(for problems: Set<Problem>) -> Notice? {
    guard let first = Problem.allCases.first(where: problems.contains) else { return nil }
    switch first {
    case .cameraDenied:
        return Notice(text: "Pixe11 may not use the camera. Turn Camera on in Settings.", opensSettings: true)
    case .localNetworkDenied:
        return Notice(text: "The PC can't reach this iPhone. Turn Local Network on in Settings.", opensSettings: true)
    case .portInUse:
        return Notice(text: "Another app uses port 4747. Close it; Pixe11 tries again by itself.", opensSettings: false)
    case .cameraFailed:
        return Notice(text: "The camera did not start. Press Stop, then Start.", opensSettings: false)
    case .cameraInterrupted:
        return Notice(text: "The camera is paused: a call or another app is using it.", opensSettings: false)
    case .noWiFi:
        return Notice(text: "No Wi-Fi. Connect this iPhone to the same network as the PC.", opensSettings: false)
    case .micDenied:
        return Notice(text: "Pixe11 may not use the microphone. Turn Microphone on in Settings.", opensSettings: true)
    case .micInterrupted:
        return Notice(text: "The microphone is paused: a call or another app is using it.", opensSettings: false)
    }
}
