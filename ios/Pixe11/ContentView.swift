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
    var sending = Sending()
    var dimmed = false
}

/// The one screen: preview, address, pairing code, the Camera and Microphone switches, Start/Stop and Dim.
struct ContentView<Preview: View>: View {
    let state: ScreenState
    let start: () -> Void
    let stop: () -> Void
    let send: (_ video: Bool?, _ audio: Bool?) -> Void
    let dim: () -> Void
    let undim: () -> Void
    @ViewBuilder let preview: Preview
    @Environment(\.openURL) private var openURL

    var body: some View {
        GeometryReader { space in
            ScrollView {   // for a small iPhone or large text
                content.padding(20).frame(minHeight: space.size.height)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .background { DotGrid().ignoresSafeArea() }
        .accessibilityHidden(state.dimmed)
        .overlay { if state.dimmed { cover } }
        .statusBarHidden(state.dimmed)
        .persistentSystemOverlays(state.dimmed ? .hidden : .automatic)
    }

    /// Dim: black all over; a tap ends it.
    private var cover: some View {
        Color.black
            .ignoresSafeArea()
            .contentShape(Rectangle())
            .onTapGesture(perform: undim)
            .accessibilityElement()
            .accessibilityLabel("The screen is dimmed. The stream goes on.")
            .accessibilityAddTraits(.isButton)
            .accessibilityAction(.default, undim)
    }

    private var content: some View {
        VStack(spacing: 16) {
            header
            ZStack {
                RoundedRectangle(cornerRadius: 14).fill(Theme.well)
                if state.running, state.sending.video {
                    preview
                        .clipShape(RoundedRectangle(cornerRadius: 14))
                        .accessibilityLabel("Camera preview")
                } else {
                    Text(state.running ? "The camera is off. The PC gets the sound only." : "Press Start, then type the code on the PC.")
                        .font(Theme.sans(15))
                        .foregroundStyle(Theme.textSecondary)
                        .multilineTextAlignment(.center)
                        .padding(24)
                }
            }
            .frame(minHeight: 200)
            .overlay(RoundedRectangle(cornerRadius: 14)
                .strokeBorder(state.live ? Theme.accent : Theme.line, lineWidth: state.live ? 2 : 1))
            if let notice = state.notice { noticeRow(notice) }
            pairing
            switches
            HStack(spacing: 12) {
                mainButton
                if state.running {
                    Button(action: dim) { buttonText("Dim", Theme.text, Theme.raised) }
                        .accessibilityHint("Makes the screen black to save power. A tap ends it.")
                }
            }
        }
    }

    private var mainButton: some View {
        Button(action: state.running ? stop : start) {
            buttonText(state.running ? "Stop" : "Start", state.running ? Theme.text : .white,
                       state.running ? Theme.raised : Theme.accent)
        }
    }

    private func buttonText(_ text: String, _ colour: Color, _ background: Color) -> some View {
        Text(text)
            .font(Theme.sans(17))
            .frame(maxWidth: .infinity, minHeight: 52)
            .foregroundStyle(colour)
            .background(background, in: RoundedRectangle(cornerRadius: 12))
    }

    private var switches: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("SEND TO PC").font(Theme.mono(12)).kerning(1).foregroundStyle(Theme.textSecondary)
            sendSwitch("Camera", on: state.sending.video, isLast: !state.sending.audio) { send($0, nil) }
            sendSwitch("Microphone", on: state.sending.audio, isLast: !state.sending.video) { send(nil, $0) }
        }
        .padding(16)
        .background(Theme.panel, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.line))
    }

    private func sendSwitch(_ name: String, on: Bool, isLast: Bool, change: @escaping (Bool) -> Void) -> some View {
        Toggle(name, isOn: Binding(get: { on }, set: change))
            .font(Theme.sans(17))
            .foregroundStyle(Theme.text)
            .tint(Theme.accent)
            .disabled(on && isLast)   // sending nothing is what Stop is for
            .accessibilityHint(on && isLast ? "At least one stays on." : "")
    }

    private var header: some View {
        HStack {
            Text("Pixe11").font(Theme.sans(24)).foregroundStyle(Theme.text)
                .lineLimit(1).minimumScaleFactor(0.6)   // with the largest text it must not break in two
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
        let name = Text(title).font(Theme.mono(12)).kerning(1).foregroundStyle(Theme.textSecondary)
        let text = Text(value)
            .font(Theme.mono(size))
            .kerning(size > 20 ? 4 : 0)
            .foregroundStyle(Theme.text)
            .textSelection(.enabled)
            .accessibilityLabel(spoken ?? value)
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline) {
                name
                Spacer()
                text
            }
            VStack(alignment: .leading, spacing: 4) {
                name
                text.minimumScaleFactor(0.5)
            }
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
