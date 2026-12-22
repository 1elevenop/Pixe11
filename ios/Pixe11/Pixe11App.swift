import SwiftUI

@main
struct Pixe11App: App {
    @StateObject private var model = StreamModel()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ContentView(state: model.screen, start: { Task { await model.start() } }, stop: model.stop) {
                PreviewView(camera: model.camera)
            }
            #if targetEnvironment(simulator)
            .task { if UserDefaults.standard.bool(forKey: "autostart") { await model.start() } }   // for the CI test
            #endif
            .onChange(of: phase) { _, new in model.scenePhase(new) }
        }
    }
}
