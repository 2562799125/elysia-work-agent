import SwiftUI
import AppKit

// MARK: - Application delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    var onTerminate: (() -> Void)?

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        guard !flag else {
            return true
        }

        sender.setActivationPolicy(.regular)
        DispatchQueue.main.async {
            var mainWindow: NSWindow?
            for window in sender.windows {
                let titleMatches = window.title.localizedCaseInsensitiveContains(AppInfo.displayName)
                let identifierMatches = window.identifier?.rawValue == "main"
                let ordinaryWindow = !(window is NSPanel)
                if titleMatches || identifierMatches || ordinaryWindow {
                    mainWindow = window
                    break
                }
            }
            if let mainWindow {
                mainWindow.deminiaturize(nil)
                mainWindow.makeKeyAndOrderFront(nil)
                mainWindow.orderFrontRegardless()
            }
            sender.activate(ignoringOtherApps: true)
        }
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        onTerminate?()
    }
}

// MARK: - Main application

@main
struct ElysiaWorkAgentApp: App {
    @StateObject private var store = WorkbenchStore()
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    var body: some Scene {
        WindowGroup(AppInfo.displayName, id: "main") {
            ContentView(store: store)
                .preferredColorScheme(.light)
                .task {
                    let currentStore = store
                    appDelegate.onTerminate = { [weak currentStore] in
                        currentStore?.stopManagedBackend()
                    }
                    await currentStore.bootstrap()
                }
        }
        .defaultSize(width: 1340, height: 840)

        MenuBarExtra("elysia", systemImage: "sparkles.rectangle.stack") {
            MenuBarExtraContent(store: store)
        }

        Settings {
            SettingsView(store: store)
        }
        .commands {
            CommandGroup(after: .newItem) {
                Button("新对话") {
                    Task {
                        _ = await store.createChat(
                            brain: "codex",
                            title: "新对话",
                            workspacePath: store.selectedWorkspace.isEmpty ? nil : store.selectedWorkspace
                        )
                    }
                }
                .keyboardShortcut("n")

                Button("引入本地文件夹…") {
                    Task {
                        await store.pickLocalFolder()
                    }
                }
                .keyboardShortcut("o")

                Button("刷新") {
                    Task {
                        await store.refreshAll()
                    }
                }
                .keyboardShortcut("r")
            }

            CommandMenu("工作台") {
                Button("命令面板") {
                    store.showCommandPalette = true
                }
                .keyboardShortcut("k")
            }
        }
    }
}

// MARK: - Menu bar content

private struct MenuBarExtraContent: View {
    @ObservedObject var store: WorkbenchStore
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(AppInfo.displayName)
                .font(.system(size: 12, weight: .semibold))
            Label(store.connectionState.rawValue, systemImage: connectionIcon)
                .font(.system(size: 11))
                .foregroundStyle(connectionColor)
            Divider()
            Button("显示主窗口") {
                NSApp.setActivationPolicy(.regular)
                openWindow(id: "main")
                DispatchQueue.main.async {
                    var mainWindow: NSWindow?
                    for window in NSApp.windows {
                        let titleMatches = window.title.localizedCaseInsensitiveContains(AppInfo.displayName)
                        let identifierMatches = window.identifier?.rawValue == "main"
                        let ordinaryWindow = !(window is NSPanel)
                        if titleMatches || identifierMatches || ordinaryWindow {
                            mainWindow = window
                            break
                        }
                    }
                    if let mainWindow {
                        mainWindow.deminiaturize(nil)
                        mainWindow.makeKeyAndOrderFront(nil)
                        mainWindow.orderFrontRegardless()
                    }
                    NSApp.activate(ignoringOtherApps: true)
                }
            }
            Button("引入本地文件夹…") {
                Task {
                    await store.pickLocalFolder()
                }
            }
            Button("打开项目目录") {
                store.openRepoInFinder()
            }
            Button("刷新并重连") {
                Task {
                    await store.bootstrap()
                }
            }
            Divider()
            Button("退出") {
                NSApplication.shared.terminate(nil)
            }
        }
        .padding(8)
    }

    private var connectionIcon: String {
        switch store.connectionState {
        case .connected:
            return "checkmark.circle.fill"
        case .connecting, .startingBackend:
            return "clock.fill"
        case .disconnected:
            return "xmark.circle.fill"
        }
    }

    private var connectionColor: Color {
        switch store.connectionState {
        case .connected:
            return StarryTheme.green
        case .connecting, .startingBackend:
            return StarryTheme.amber
        case .disconnected:
            return StarryTheme.rose
        }
    }
}
