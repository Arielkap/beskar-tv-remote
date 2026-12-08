import SwiftUI

@main
struct BeskarTVRemoteApp: App {
    @StateObject private var state = RemoteState()

    var body: some Scene {
        MenuBarExtra {
            RemoteView(state: state, isStandaloneWindow: false)
        } label: {
            Label("Beskar TV", systemImage: "appletvremote.gen4.fill")
        }
        .menuBarExtraStyle(.window)

        Window("Beskar TV Remote", id: "remote-window") {
            RemoteView(state: state, isStandaloneWindow: true)
        }
        .windowResizability(.contentSize)
    }
}
