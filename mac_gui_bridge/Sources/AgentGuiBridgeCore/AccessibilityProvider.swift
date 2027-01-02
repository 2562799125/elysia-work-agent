import Foundation
import AppKit
import ApplicationServices

public struct AccessibilityElementSnapshot: Codable, Hashable, Sendable {
    public var elementId: String
    public var role: String
    public var title: String
    public var identifier: String
    public var value: String?
    public var isEditable: Bool
    public var isEnabled: Bool
    public var isVisible: Bool

    public init(elementId: String = UUID().uuidString, role: String = "", title: String = "",
                identifier: String = "", value: String? = nil, isEditable: Bool = false,
                isEnabled: Bool = true, isVisible: Bool = true) {
        self.elementId = elementId; self.role = role; self.title = title; self.identifier = identifier
        self.value = value; self.isEditable = isEditable; self.isEnabled = isEnabled; self.isVisible = isVisible
    }
}

public struct RunningAppSnapshot: Codable, Hashable, Sendable {
    public var processIdentifier: Int32
    public var bundleIdentifier: String
    public var localizedName: String
    public var isActive: Bool

    public init(processIdentifier: Int32, bundleIdentifier: String, localizedName: String = "", isActive: Bool = false) {
        self.processIdentifier = processIdentifier; self.bundleIdentifier = bundleIdentifier
        self.localizedName = localizedName; self.isActive = isActive
    }
}

public protocol AccessibilityProviding: AnyObject {
    var isTrusted: Bool { get }
    @discardableResult func promptForTrust() -> Bool
    func openAccessibilitySettings()
    func runningApps() -> [RunningAppSnapshot]
    func windows(for app: RunningAppSnapshot) -> [AccessibilityElementSnapshot]
    func findEditableInputs(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot]
    func findSendButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot]
    func findStopButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot]
    func setText(_ text: String, in element: AccessibilityElementSnapshot) -> Bool
    func readText(from element: AccessibilityElementSnapshot) -> String?
    func pressButton(_ element: AccessibilityElementSnapshot) -> Bool
    func readReplySnapshot(in window: AccessibilityElementSnapshot) -> AccessibilityElementSnapshot?
}

/// A deterministic provider used by unit tests and by integration harnesses.
public final class FakeAccessibilityProvider: AccessibilityProviding {
    public var trusted: Bool
    public var apps: [RunningAppSnapshot]
    public var windowsByApp: [Int32: [AccessibilityElementSnapshot]]
    public var editableInputsByWindow: [String: [AccessibilityElementSnapshot]]
    public var sendButtonsByWindow: [String: [AccessibilityElementSnapshot]]
    public var stopButtonsByWindow: [String: [AccessibilityElementSnapshot]]
    public var stopButtonsSequenceByWindow: [String: [[AccessibilityElementSnapshot]]]
    public var replySnapshotsByWindow: [String: [AccessibilityElementSnapshot]]
    public var setTextSucceeds: Bool
    public var pressButtonSucceeds: Bool
    public var readTextOverrides: [String: String?]
    public private(set) var texts: [String: String]
    public private(set) var pressedElementIds: [String]
    public private(set) var settingsOpened = false
    private var replyIndices: [String: Int] = [:]
    private var stopIndices: [String: Int] = [:]

    public init(
        trusted: Bool = true,
        apps: [RunningAppSnapshot] = [],
        windowsByApp: [Int32: [AccessibilityElementSnapshot]] = [:],
        editableInputsByWindow: [String: [AccessibilityElementSnapshot]] = [:],
        sendButtonsByWindow: [String: [AccessibilityElementSnapshot]] = [:],
        stopButtonsByWindow: [String: [AccessibilityElementSnapshot]] = [:],
        stopButtonsSequenceByWindow: [String: [[AccessibilityElementSnapshot]]] = [:],
        replySnapshotsByWindow: [String: [AccessibilityElementSnapshot]] = [:],
        setTextSucceeds: Bool = true,
        pressButtonSucceeds: Bool = true
    ) {
        self.trusted = trusted; self.apps = apps; self.windowsByApp = windowsByApp
        self.editableInputsByWindow = editableInputsByWindow; self.sendButtonsByWindow = sendButtonsByWindow
        self.stopButtonsByWindow = stopButtonsByWindow; self.stopButtonsSequenceByWindow = stopButtonsSequenceByWindow
        self.replySnapshotsByWindow = replySnapshotsByWindow
        self.setTextSucceeds = setTextSucceeds; self.pressButtonSucceeds = pressButtonSucceeds
        self.readTextOverrides = [:]; self.texts = [:]; self.pressedElementIds = []
    }

    public var isTrusted: Bool { trusted }
    @discardableResult public func promptForTrust() -> Bool { trusted }
    public func openAccessibilitySettings() { settingsOpened = true }
    public func runningApps() -> [RunningAppSnapshot] { apps }
    public func windows(for app: RunningAppSnapshot) -> [AccessibilityElementSnapshot] { windowsByApp[app.processIdentifier] ?? [] }
    public func findEditableInputs(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        editableInputsByWindow[window.elementId] ?? []
    }
    public func findSendButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        sendButtonsByWindow[window.elementId] ?? []
    }
    public func findStopButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        if let sequence = stopButtonsSequenceByWindow[window.elementId], !sequence.isEmpty {
            let index = stopIndices[window.elementId, default: 0]
            stopIndices[window.elementId] = min(index + 1, sequence.count - 1)
            return sequence[index]
        }
        return stopButtonsByWindow[window.elementId] ?? []
    }
    public func setText(_ text: String, in element: AccessibilityElementSnapshot) -> Bool {
        guard setTextSucceeds else { return false }
        texts[element.elementId] = text
        return true
    }
    public func readText(from element: AccessibilityElementSnapshot) -> String? {
        if let override = readTextOverrides[element.elementId] { return override }
        return texts[element.elementId] ?? element.value
    }
    public func pressButton(_ element: AccessibilityElementSnapshot) -> Bool {
        guard pressButtonSucceeds else { return false }
        pressedElementIds.append(element.elementId)
        return true
    }
    public func readReplySnapshot(in window: AccessibilityElementSnapshot) -> AccessibilityElementSnapshot? {
        let values = replySnapshotsByWindow[window.elementId] ?? []
        guard !values.isEmpty else { return nil }
        let index = replyIndices[window.elementId, default: 0]
        replyIndices[window.elementId] = min(index + 1, values.count - 1)
        return values[index]
    }

    public func resetReplySequence() { replyIndices.removeAll(); stopIndices.removeAll() }
}

/// Real macOS Accessibility implementation. It uses AX roles and attributes and
/// never uses screen coordinates or synthetic global keyboard shortcuts.
public final class SystemAccessibilityProvider: AccessibilityProviding {
    private var elements: [String: AXUIElement] = [:]
    private let lock = NSLock()

    public init() {}

    public var isTrusted: Bool { AXIsProcessTrusted() }

    @discardableResult public func promptForTrust() -> Bool {
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        return AXIsProcessTrustedWithOptions(options)
    }

    public func openAccessibilitySettings() {
        guard let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") else { return }
        NSWorkspace.shared.open(url)
    }

    public func runningApps() -> [RunningAppSnapshot] {
        NSWorkspace.shared.runningApplications.compactMap { app in
            guard let bundle = app.bundleIdentifier, app.processIdentifier > 0 else { return nil }
            return RunningAppSnapshot(processIdentifier: app.processIdentifier, bundleIdentifier: bundle,
                                      localizedName: app.localizedName ?? "", isActive: app.isActive)
        }
    }

    public func windows(for app: RunningAppSnapshot) -> [AccessibilityElementSnapshot] {
        let application = AXUIElementCreateApplication(app.processIdentifier)
        guard let values = copyAttribute(application, kAXWindowsAttribute) as? [AXUIElement] else { return [] }
        return values.map { snapshot(for: $0) }
    }

    public func findEditableInputs(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        descendants(of: window).filter { element in
            let role = element.role.lowercased()
            return element.isEditable || role == kAXTextFieldRole.lowercased() || role == kAXTextAreaRole.lowercased() || role == kAXComboBoxRole.lowercased()
        }
    }

    public func findSendButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        descendants(of: window).filter { element in
            guard element.role == kAXButtonRole else { return false }
            let text = "\(element.title) \(element.identifier)".lowercased()
            return ["send", "发送", "submit", "提交", "enter"].contains { text.contains($0) }
        }
    }

    public func findStopButtons(in window: AccessibilityElementSnapshot) -> [AccessibilityElementSnapshot] {
        descendants(of: window).filter { element in
            guard element.role == kAXButtonRole else { return false }
            let text = "\(element.title) \(element.identifier)".lowercased()
            return ["stop", "停止", "cancel", "取消"].contains { text.contains($0) }
        }
    }

    public func setText(_ text: String, in element: AccessibilityElementSnapshot) -> Bool {
        guard let ax = axElement(for: element.elementId) else { return false }
        return AXUIElementSetAttributeValue(ax, kAXValueAttribute as CFString, text as CFTypeRef) == .success
    }

    public func readText(from element: AccessibilityElementSnapshot) -> String? {
        if let value = element.value { return value }
        guard let ax = axElement(for: element.elementId) else { return nil }
        return copyAttribute(ax, kAXValueAttribute) as? String
    }

    public func pressButton(_ element: AccessibilityElementSnapshot) -> Bool {
        guard let ax = axElement(for: element.elementId) else { return false }
        return AXUIElementPerformAction(ax, kAXPressAction as CFString) == .success
    }

    public func readReplySnapshot(in window: AccessibilityElementSnapshot) -> AccessibilityElementSnapshot? {
        let candidates = descendants(of: window).filter { element in
            let role = element.role.lowercased()
            return [kAXStaticTextRole.lowercased(), kAXTextAreaRole.lowercased(), "AXWebArea".lowercased()].contains(role)
        }
        return candidates.max { ($0.value?.count ?? 0) < ($1.value?.count ?? 0) }
    }

    private func axElement(for id: String) -> AXUIElement? {
        lock.lock(); defer { lock.unlock() }
        return elements[id]
    }

    private func register(_ element: AXUIElement) -> String {
        let id = UUID().uuidString
        lock.lock(); elements[id] = element; lock.unlock()
        return id
    }

    private func snapshot(for element: AXUIElement) -> AccessibilityElementSnapshot {
        let id = register(element)
        let role = copyAttribute(element, kAXRoleAttribute) as? String ?? ""
        let title = copyAttribute(element, kAXTitleAttribute) as? String ?? ""
        let identifier = copyAttribute(element, kAXIdentifierAttribute) as? String ?? ""
        let value = copyAttribute(element, kAXValueAttribute) as? String
        let editable = (copyAttribute(element, kAXEnabledAttribute) as? Bool ?? true) &&
            (role == kAXTextFieldRole || role == kAXTextAreaRole || role == kAXComboBoxRole)
        let enabled = copyAttribute(element, kAXEnabledAttribute) as? Bool ?? true
        return AccessibilityElementSnapshot(elementId: id, role: role, title: title, identifier: identifier,
                                            value: value, isEditable: editable, isEnabled: enabled, isVisible: true)
    }

    private func descendants(of root: AccessibilityElementSnapshot, depth: Int = 0) -> [AccessibilityElementSnapshot] {
        guard depth < 12, let ax = axElement(for: root.elementId) else { return [] }
        var result: [AccessibilityElementSnapshot] = []
        guard let children = copyAttribute(ax, kAXChildrenAttribute) as? [AXUIElement] else { return result }
        for child in children {
            let childSnapshot = snapshot(for: child)
            result.append(childSnapshot)
            result.append(contentsOf: descendants(of: childSnapshot, depth: depth + 1))
        }
        return result
    }

    private func copyAttribute(_ element: AXUIElement, _ attribute: String) -> CFTypeRef? {
        var value: CFTypeRef?
        let error = AXUIElementCopyAttributeValue(element, attribute as CFString, &value)
        return error == .success ? value : nil
    }
}
