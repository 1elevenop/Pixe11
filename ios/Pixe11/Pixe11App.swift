import SwiftUI

@main
struct Pixe11App: App {
    var body: some Scene {
        WindowGroup {
            ContentView(state: ScreenState(), start: {}, stop: {}) { EmptyView() }
        }
    }
}
