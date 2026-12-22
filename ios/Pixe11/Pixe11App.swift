import SwiftUI

@main
struct Pixe11App: App {
    @StateObject private var model = StreamModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ContentView(state: model.screen, start: { Task { await model.start() } }, stop: model.stop,
                        send: { video, audio in Task { await model.send(video: video, audio: audio) } },
                        dim: model.dim, undim: model.undim) {
                PreviewView(camera: model.camera)
            }
            #if targetEnvironment(simulator)
            .task {   // for the CI test
                if UserDefaults.standard.bool(forKey: "autostart") { await model.start() }
                if UserDefaults.standard.bool(forKey: "dimmed") { model.dim() }
            }
            #endif
            .onChange(of: phase) { _, new in model.scenePhase(new) }
        }
    }
}
