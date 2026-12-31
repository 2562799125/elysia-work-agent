import SwiftUI

// MARK: - Application entry point

@main
struct ElysiaWorkAgentMobileApp: App {
    @StateObject private var store = MobileStore()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView(store: store)
                .preferredColorScheme(.light)
                .task {
                    await store.bootstrap()
                }
                .onChange(of: scenePhase) { _, phase in
                    store.scenePhaseChanged(phase)
                }
        }
    }
}
