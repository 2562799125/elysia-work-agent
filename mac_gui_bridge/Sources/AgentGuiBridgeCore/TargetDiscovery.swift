import Foundation

public struct DiscoveredTarget: Hashable, Sendable {
    public let profile: AppProfileConfig
    public let application: RunningAppSnapshot
    public let window: AccessibilityElementSnapshot
    public let actualBundleIdentifier: String

    public init(profile: AppProfileConfig, application: RunningAppSnapshot, window: AccessibilityElementSnapshot) {
        self.profile = profile; self.application = application; self.window = window
        self.actualBundleIdentifier = application.bundleIdentifier
    }
}

public final class TargetDiscovery {
    private let provider: AccessibilityProviding
    public init(provider: AccessibilityProviding) { self.provider = provider }

    public func discover(profile: AppProfileConfig) throws -> DiscoveredTarget {
        let expected = Set(profile.bundleIdentifiers.map { $0.lowercased() })
        let apps = provider.runningApps().filter { app in
            expected.isEmpty || expected.contains(app.bundleIdentifier.lowercased())
        }
        guard let app = apps.first else {
            throw BridgeError(code: .targetAppNotRunning, message: "Target application is not running")
        }
        let windows = provider.windows(for: app)
        guard !windows.isEmpty else {
            throw BridgeError(code: .targetWindowNotFound, message: "Target window was not found")
        }
        let selected: AccessibilityElementSnapshot?
        if profile.windowTitleHints.isEmpty {
            selected = windows.first
        } else {
            selected = windows.first { window in
                let haystack = "\(window.title) \(window.identifier)".lowercased()
                return profile.windowTitleHints.contains { haystack.contains($0.lowercased()) }
            }
        }
        guard let window = selected else {
            throw BridgeError(code: .targetWindowNotFound, message: "Target window was not found")
        }
        return DiscoveredTarget(profile: profile, application: app, window: window)
    }
}
