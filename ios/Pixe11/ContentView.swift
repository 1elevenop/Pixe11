import PhoneCamKit
import SwiftUI

/// Everything the screen shows.
struct ScreenState: Equatable {
    var running = false
    var live = false
    var code = "----"
    var address: String?
    var failures = 0
    var notice: Notice?
}

/// The one screen: preview, address, pairing code, Start/Stop.
struct ContentView<Preview: View>: View {
    let state: ScreenState
    let start: () -> Void
    let stop: () -> Void
    @ViewBuilder let preview: Preview
    @Environment(\.openURL) private var openURL

    var body: some View {
        VStack(spacing: 16) {
            header
            ZStack {
                RoundedRectangle(cornerRadius: 14).fill(Theme.well)
                if state.running {
                    preview
                        .clipShape(RoundedRectangle(cornerRadius: 14))
                        .accessibilityLabel("Camera preview")
                } else {
                    Text("Press Start, then type the code on the PC.")
                        .font(Theme.sans(15))
                        .foregroundStyle(Theme.textSecondary)
                        .multilineTextAlignment(.center)
                        .padding(24)
                }
            }
            .overlay(RoundedRectangle(cornerRadius: 14)
                .strokeBorder(state.live ? Theme.accent : Theme.line, lineWidth: state.live ? 2 : 1))
            if let notice = state.notice { noticeRow(notice) }
            pairing
            Button(action: state.running ? stop : start) {
                Text(state.running ? "Stop" : "Start")
                    .font(Theme.sans(17))
                    .frame(maxWidth: .infinity, minHeight: 52)
                    .foregroundStyle(state.running ? Theme.text : .white)
                    .background(state.running ? Theme.raised : Theme.accent, in: RoundedRectangle(cornerRadius: 12))
            }
        }
        .padding(20)
        .background { DotGrid().ignoresSafeArea() }
    }

    private var header: some View {
        HStack {
            Text("Pixe11").font(Theme.sans(24)).foregroundStyle(Theme.text)
            Spacer()
            HStack(spacing: 6) {
                Circle().fill(state.live ? Theme.accent : Theme.textSecondary).frame(width: 8, height: 8)
                Text(state.live ? "Live" : state.running ? "Waiting for the PC" : "Off")
                    .font(Theme.mono(13))
                    .foregroundStyle(state.live ? Theme.text : Theme.textSecondary)
            }
            .accessibilityElement(children: .combine)
        }
    }

    private var pairing: some View {
        VStack(alignment: .leading, spacing: 12) {
            row("ADDRESS", state.address.map { "\($0):4747" } ?? "No Wi-Fi", size: 17)
            Divider().overlay(Theme.line)
            row("CODE", state.code, size: 30, spoken: state.code.map(String.init).joined(separator: " "))
            if state.failures > 0 {
                Text(state.failures == 1 ? "1 failed pairing attempt" : "\(state.failures) failed pairing attempts")
                    .font(Theme.sans(13))
                    .foregroundStyle(Theme.warning)
            }
        }
        .padding(16)
        .background(Theme.panel, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.line))
    }

    private func row(_ title: String, _ value: String, size: CGFloat, spoken: String? = nil) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(Theme.mono(12)).kerning(1).foregroundStyle(Theme.textSecondary)
            Spacer()
            Text(value)
                .font(Theme.mono(size))
                .kerning(size > 20 ? 4 : 0)
                .foregroundStyle(Theme.text)
                .textSelection(.enabled)
                .accessibilityLabel(spoken ?? value)
        }
    }

    private func noticeRow(_ notice: Notice) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(notice.text).font(Theme.sans(15)).foregroundStyle(Theme.warning)
            if notice.opensSettings {
                Button("Open Settings") {
                    if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                }
                .font(Theme.sans(15))
                .foregroundStyle(Theme.text)
                .underline()
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The faint technical dot grid behind everything.
private struct DotGrid: View {
    var body: some View {
        Canvas { context, size in
            for x in stride(from: CGFloat(11), to: size.width, by: 22) {
                for y in stride(from: CGFloat(11), to: size.height, by: 22) {
                    context.fill(Path(ellipseIn: CGRect(x: x - 0.9, y: y - 0.9, width: 1.8, height: 1.8)),
                                 with: .color(Theme.grid))
                }
            }
        }
        .background(Theme.background)
    }
}
