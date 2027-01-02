import Foundation
import SwiftUI

// MARK: - Application metadata

enum AppInfo {
    static let displayName = "elysia work agent v3.04"
    static let bundleId = "com.elysia.workagent.native"
    static let shortVersion = "3.04"
    static let build = "17"
    static let tag = "v3.04"
    static let versionBadge = "v3.04"
    static let versionLabel = versionBadge
}

// MARK: - GUI Bridge models

struct GuiBridgeInfo: Codable, Identifiable, Hashable {
    let bridgeId: String
    let hostName: String
    let platform: String
    let status: String
    let activeJobId: String?
    let permissionState: String
    let lastError: String?
    let capabilities: [String]
    let appProfiles: [String]
    let approvalModes: [String]
    let heartbeatAgeSeconds: Double?

    var id: String { bridgeId }

    var isOnline: Bool {
        ["online", "connected", "busy"].contains(status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased())
    }

    init(
        bridgeId: String,
        hostName: String = "",
        platform: String = "macos",
        status: String = "offline",
        activeJobId: String? = nil,
        permissionState: String = "",
        lastError: String? = nil,
        capabilities: [String] = [],
        appProfiles: [String] = [],
        approvalModes: [String] = [],
        heartbeatAgeSeconds: Double? = nil
    ) {
        self.bridgeId = bridgeId
        self.hostName = hostName
        self.platform = platform
        self.status = status
        self.activeJobId = activeJobId
        self.permissionState = permissionState
        self.lastError = lastError
        self.capabilities = capabilities
        self.appProfiles = appProfiles
        self.approvalModes = approvalModes
        self.heartbeatAgeSeconds = heartbeatAgeSeconds
    }

    private enum CodingKeys: String, CodingKey {
        case bridgeId = "bridge_id"
        case hostName = "host_name"
        case platform
        case status
        case activeJobId = "active_job_id"
        case permissionState = "permission_state"
        case lastError = "last_error"
        case capabilities
        case appProfiles = "app_profiles"
        case approvalModes = "approval_modes"
        case heartbeatAgeSeconds = "heartbeat_age_seconds"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        bridgeId = try container.decodeIfPresent(String.self, forKey: .bridgeId) ?? ""
        hostName = try container.decodeIfPresent(String.self, forKey: .hostName) ?? ""
        platform = try container.decodeIfPresent(String.self, forKey: .platform) ?? "macos"
        status = try container.decodeIfPresent(String.self, forKey: .status) ?? "offline"
        activeJobId = try container.decodeIfPresent(String.self, forKey: .activeJobId)
        permissionState = try container.decodeIfPresent(String.self, forKey: .permissionState) ?? ""
        lastError = try container.decodeIfPresent(String.self, forKey: .lastError)
        capabilities = try container.decodeIfPresent([String].self, forKey: .capabilities) ?? []
        appProfiles = try container.decodeIfPresent([String].self, forKey: .appProfiles) ?? []
        approvalModes = try container.decodeIfPresent([String].self, forKey: .approvalModes) ?? []
        heartbeatAgeSeconds = try container.decodeIfPresent(Double.self, forKey: .heartbeatAgeSeconds)
    }
}

struct GuiBridgeJobInfo: Codable, Identifiable, Hashable {
    let jobId: String
    let bridgeId: String
    let appProfile: String
    let status: String
    let errorCode: String?
    let errorMessage: String?
    let replyText: String?
    let promptPreview: String?

    var id: String { jobId }

    init(
        jobId: String,
        bridgeId: String,
        appProfile: String = "",
        status: String = "queued",
        errorCode: String? = nil,
        errorMessage: String? = nil,
        replyText: String? = nil,
        promptPreview: String? = nil
    ) {
        self.jobId = jobId
        self.bridgeId = bridgeId
        self.appProfile = appProfile
        self.status = status
        self.errorCode = errorCode
        self.errorMessage = errorMessage
        self.replyText = replyText
        self.promptPreview = promptPreview
    }

    private enum CodingKeys: String, CodingKey {
        case jobId = "job_id"
        case bridgeId = "bridge_id"
        case appProfile = "app_profile"
        case status
        case errorCode = "error_code"
        case errorMessage = "error_message"
        case replyText = "reply_text"
        case promptPreview = "prompt_preview"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        jobId = try container.decodeIfPresent(String.self, forKey: .jobId) ?? ""
        bridgeId = try container.decodeIfPresent(String.self, forKey: .bridgeId) ?? ""
        appProfile = try container.decodeIfPresent(String.self, forKey: .appProfile) ?? ""
        status = try container.decodeIfPresent(String.self, forKey: .status) ?? "queued"
        errorCode = try container.decodeIfPresent(String.self, forKey: .errorCode)
        errorMessage = try container.decodeIfPresent(String.self, forKey: .errorMessage)
        replyText = try container.decodeIfPresent(String.self, forKey: .replyText)
        promptPreview = try container.decodeIfPresent(String.self, forKey: .promptPreview)
    }
}

struct GuiBridgeTargetItem: Codable, Identifiable, Hashable {
    let id: String
    let bridgeId: String
    let appProfile: String
    let displayName: String
    let isOnline: Bool

    static let duoDefaults: [GuiBridgeTargetItem] = [
        GuiBridgeTargetItem(id: "mac-codex-gui", bridgeId: "bridge-macos-local", appProfile: "codex", displayName: "mac-codex-gui", isOnline: false),
        GuiBridgeTargetItem(id: "mac-chatgpt-gui", bridgeId: "bridge-macos-local", appProfile: "chatgpt", displayName: "mac-chatgpt-gui", isOnline: false),
        GuiBridgeTargetItem(id: "mac-antigravity-gui", bridgeId: "bridge-macos-local", appProfile: "antigravity", displayName: "mac-antigravity-gui", isOnline: false)
    ]

    private enum CodingKeys: String, CodingKey {
        case id
        case bridgeId = "bridge_id"
        case appProfile = "app_profile"
        case displayName = "display_name"
        case isOnline = "is_online"
    }
}

// MARK: - Navigation and connection state

enum WorkbenchTab: String, CaseIterable, Identifiable {
    case cliDirect
    case duo
    case remote

    var id: String {
        rawValue
    }

    var title: String {
        switch self {
        case .cliDirect:
            return "CLI 直控"
        case .duo:
            return "双端交流"
        case .remote:
            return "远程桌面"
        }
    }

    var icon: String {
        switch self {
        case .cliDirect:
            return "terminal"
        case .duo:
            return "arrow.left.arrow.right"
        case .remote:
            return "desktopcomputer"
        }
    }
}

enum CliSubMode: String, CaseIterable, Identifiable {
    case chat
    case terminal

    var id: String { rawValue }

    var title: String {
        switch self {
        case .chat:
            return "对话"
        case .terminal:
            return "终端"
        }
    }

    var icon: String {
        switch self {
        case .chat:
            return "bubble.left.and.bubble.right"
        case .terminal:
            return "terminal"
        }
    }
}

enum ChatPermissionMode: String, CaseIterable, Identifiable {
    case review
    case auto
    case turbo

    var id: String { rawValue }

    var title: String {
        switch self {
        case .review:
            return "请求审查"
        case .auto:
            return "自动"
        case .turbo:
            return "极速"
        }
    }

    var subtitle: String {
        switch self {
        case .review:
            return "在沙箱/计划模式运行；执行敏感操作前先询问。"
        case .auto:
            return "在工作区范围内自动执行编辑与安全命令。"
        case .turbo:
            return "无限制自动放行所有命令（仅限可信任务）。"
        }
    }

    var icon: String {
        switch self {
        case .review:
            return "lock.shield"
        case .auto:
            return "shield"
        case .turbo:
            return "exclamationmark.shield"
        }
    }

    static func from(_ raw: String) -> ChatPermissionMode {
        ChatPermissionMode(rawValue: raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) ?? .review
    }
}

enum ConnectionState: String {
    case connecting = "连接中"
    case startingBackend = "启动后端中…"
    case connected = "已连接"
    case disconnected = "未连接"
}

// MARK: - Defensive JSON helpers

private func jsonValue(_ json: [String: Any], keys: [String]) -> Any? {
    for key in keys {
        if let value = json[key], !(value is NSNull) {
            return value
        }
    }
    return nil
}

func jsonString(_ json: [String: Any], _ keys: String..., default fallback: String = "") -> String {
    for key in keys {
        guard let value = json[key], !(value is NSNull) else {
            continue
        }
        if let string = value as? String, !string.isEmpty {
            return string
        }
        if let number = value as? NSNumber {
            return number.stringValue
        }
    }
    return fallback
}

func jsonInt(_ json: [String: Any], _ keys: String..., default fallback: Int = 0) -> Int {
    guard let value = jsonValue(json, keys: keys) else {
        return fallback
    }
    if let integer = value as? Int {
        return integer
    }
    if let number = value as? NSNumber, String(cString: number.objCType) != "c" {
        return number.intValue
    }
    if let string = value as? String, let integer = Int(string.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return integer
    }
    return fallback
}

func jsonDouble(_ json: [String: Any], _ keys: String..., default fallback: Double = 0) -> Double {
    guard let value = jsonValue(json, keys: keys) else {
        return fallback
    }
    if let double = value as? Double {
        return double
    }
    if let number = value as? NSNumber, String(cString: number.objCType) != "c" {
        return number.doubleValue
    }
    if let string = value as? String, let double = Double(string.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return double
    }
    return fallback
}

func jsonBool(_ json: [String: Any], _ keys: String..., default fallback: Bool = false) -> Bool {
    guard let value = jsonValue(json, keys: keys) else {
        return fallback
    }
    if let boolean = value as? Bool {
        return boolean
    }
    if let number = value as? NSNumber {
        return number.boolValue
    }
    if let string = value as? String {
        switch string.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "true", "yes", "1", "on":
            return true
        case "false", "no", "0", "off":
            return false
        default:
            return fallback
        }
    }
    return fallback
}

func jsonDict(_ json: [String: Any], _ keys: String..., default fallback: [String: Any] = [:]) -> [String: Any] {
    for key in keys {
        guard let value = json[key], !(value is NSNull), let dictionary = value as? [String: Any] else {
            continue
        }
        if !dictionary.isEmpty {
            return dictionary
        }
    }
    return fallback
}

func jsonArray(_ json: [String: Any], _ keys: String..., default fallback: [Any] = []) -> [Any] {
    for key in keys {
        guard let value = json[key], !(value is NSNull), let array = value as? [Any] else {
            continue
        }
        if !array.isEmpty {
            return array
        }
    }
    return fallback
}

func jsonStringArray(_ json: [String: Any], _ keys: String..., default fallback: [String] = []) -> [String] {
    for key in keys {
        guard let value = json[key], !(value is NSNull), let array = value as? [Any] else {
            continue
        }
        let strings = array.compactMap { item in
            if let string = item as? String {
                return string
            }
            if let number = item as? NSNumber {
                return number.stringValue
            }
            return nil
        }
        if !strings.isEmpty {
            return strings
        }
    }
    return fallback
}

private func jsonOptionalString(_ json: [String: Any], _ keys: String...) -> String? {
    for key in keys {
        guard let value = json[key], !(value is NSNull) else {
            continue
        }
        if let string = value as? String, !string.isEmpty {
            return string
        }
        if let number = value as? NSNumber {
            return number.stringValue
        }
    }
    return nil
}

private func jsonTimestamp(_ json: [String: Any], _ keys: String...) -> Double? {
    guard let value = jsonValue(json, keys: keys) else {
        return nil
    }
    if let number = value as? NSNumber {
        return number.doubleValue
    }
    if let string = value as? String {
        if let number = Double(string.trimmingCharacters(in: .whitespacesAndNewlines)) {
            return number
        }
        if let date = ISO8601DateFormatter().date(from: string) {
            return date.timeIntervalSince1970
        }
    }
    return nil
}

// MARK: - Backend and worker models

struct BackendOption: Identifiable, Hashable {
    let id: String
    var label: String
    var kind: String
    var installed: Bool
    var available: Bool

    init(
        id: String,
        label: String,
        kind: String = "",
        installed: Bool = true,
        available: Bool = true
    ) {
        self.id = id
        self.label = label
        self.kind = kind
        self.installed = installed
        self.available = available
    }

    init?(json: [String: Any]) {
        let backendID = jsonString(json, "id", "backend", "name")
        guard !backendID.isEmpty else {
            return nil
        }
        self.init(
            id: backendID,
            label: jsonString(json, "label", "display_name", "name", default: backendID),
            kind: jsonString(json, "kind", "type", default: ""),
            installed: jsonBool(json, "installed", default: true),
            available: jsonBool(json, "available", default: true)
        )
    }
}

struct SlotLogEntry: Identifiable, Hashable {
    let id: String
    let ts: Double
    let stream: String
    let phase: String
    let line: String

    init(
        id: String = UUID().uuidString,
        ts: Double = Date().timeIntervalSince1970,
        stream: String = "",
        phase: String = "",
        line: String
    ) {
        self.id = id
        self.ts = ts
        self.stream = stream
        self.phase = phase
        self.line = line
    }
}

struct AgentSlot: Identifiable, Hashable {
    let id: String
    var slotId: String
    var displayName: String
    var role: String
    var status: String
    var hostName: String
    var tailscaleIp: String
    var workspace: String
    var backend: String
    var defaultBackend: String
    var manualBackend: Bool
    var isDefaultPlanner: Bool
    var currentStage: String
    var currentCommand: String
    var currentTaskId: String?
    var deviceId: String
    var ptyShell: Bool
    var ptyActiveCount: Int
    var availableBackends: [BackendOption]
    var logs: [String]
    var startedAt: Double?
    var hasListDirs: Bool

    var isOnline: Bool {
        status.lowercased() != "offline"
    }

    var hasTerminalBackend: Bool {
        guard isOnline else {
            return false
        }
        if ptyShell {
            return true
        }
        if availableBackends.isEmpty {
            return backend.hasPrefix("cli:")
        }
        return availableBackends.contains { $0.id.hasPrefix("cli:") && $0.available }
    }

    var matchingTerminalBackend: String? {
        let availableCLI = availableBackends.filter {
            $0.id.hasPrefix("cli:") && $0.available && $0.installed
        }
        let fallbackCLI = availableBackends.first {
            $0.id.hasPrefix("cli:") && $0.available
        }
        let normalizedSlotID = slotId.lowercased()
        var preferredIDs: [String] = []
        if backend.lowercased().hasPrefix("cli:") {
            preferredIDs.append(backend)
        }
        if normalizedSlotID == "mac-antigravity" {
            preferredIDs.append("cli:agy")
        } else if normalizedSlotID.hasPrefix("mac-") {
            preferredIDs.append("cli:" + String(normalizedSlotID.dropFirst(4)))
        }
        let uniquePreferredIDs = preferredIDs.reduce(into: [String]()) { result, id in
            if !result.contains(where: { $0.caseInsensitiveCompare(id) == .orderedSame }) {
                result.append(id)
            }
        }
        if let preferred = availableCLI.first(where: { option in
            uniquePreferredIDs.contains { preferredID in
                preferredID.caseInsensitiveCompare(option.id) == .orderedSame
            }
        }) {
            return preferred.id
        }
        return fallbackCLI?.id
    }

    var label: String {
        displayName.isEmpty ? slotId : displayName
    }

    func displayLabel(in tab: WorkbenchTab) -> String {
        guard tab == .duo else {
            return label
        }
        let normalizedSlotID = slotId.lowercased()
        let normalizedBackend = backend.lowercased()
        let normalizedLabel = label.lowercased()
        if normalizedSlotID == "mac-antigravity" {
            return "mac-antigravity-gui"
        }
        if normalizedBackend == "mcp:codex-mac" || normalizedLabel == "mac-codex-cli" {
            return label
        }
        if normalizedLabel.hasSuffix("-cli") {
            return String(label.dropLast(4)) + "-gui"
        }
        return label
    }

    func displayBackendBadge(in tab: WorkbenchTab) -> String {
        let normalizedBackend = backend.lowercased()
        if tab == .duo && normalizedBackend == "cli:agy" {
            return "GUI·桌面端"
        }
        if normalizedBackend == "mcp:codex-mac" {
            return "CLI·MCP"
        }
        if normalizedBackend.hasPrefix("mcp:") {
            return "GUI·MCP"
        }
        if normalizedBackend == "api" {
            return "纯 API"
        }
        if !isOnline && backend.isEmpty {
            return "离线"
        }
        return backend
    }

    var statusChinese: String {
        switch status.lowercased() {
        case "busy":
            return "工作中"
        case "idle", "online":
            return "在线"
        default:
            return "离线"
        }
    }

    var primaryApp: String {
        let value = "\(slotId) \(backend)".lowercased()
        if value.contains("antigravity") || value.contains("agy") {
            return "antigravity"
        }
        if value.contains("codex") {
            return "codex"
        }
        if value.contains("gemini") {
            return "gemini"
        }
        return ""
    }

    init(
        id: String,
        slotId: String,
        displayName: String,
        role: String,
        status: String = "offline",
        hostName: String = "",
        tailscaleIp: String = "",
        workspace: String = "",
        backend: String = "",
        defaultBackend: String = "",
        manualBackend: Bool = false,
        isDefaultPlanner: Bool = false,
        currentStage: String = "",
        currentCommand: String = "",
        currentTaskId: String? = nil,
        deviceId: String = "",
        ptyShell: Bool = false,
        ptyActiveCount: Int = 0,
        availableBackends: [BackendOption] = [],
        logs: [String] = [],
        startedAt: Double? = nil,
        hasListDirs: Bool = false
    ) {
        self.id = id
        self.slotId = slotId
        self.displayName = displayName
        self.role = role
        self.status = status
        self.hostName = hostName
        self.tailscaleIp = tailscaleIp
        self.workspace = workspace
        self.backend = backend
        self.defaultBackend = defaultBackend
        self.manualBackend = manualBackend
        self.isDefaultPlanner = isDefaultPlanner
        self.currentStage = currentStage
        self.currentCommand = currentCommand
        self.currentTaskId = currentTaskId
        self.deviceId = deviceId
        self.ptyShell = ptyShell
        self.ptyActiveCount = ptyActiveCount
        self.availableBackends = availableBackends
        self.logs = logs
        self.startedAt = startedAt
        self.hasListDirs = hasListDirs
    }

    init?(json: [String: Any]) {
        let resolvedSlotID = jsonString(json, "slot_id", "id")
        guard !resolvedSlotID.isEmpty else {
            return nil
        }

        let rawBackends = jsonArray(json, "backends", "available_backends", "effective_backends", "agent_backends")
        let parsedBackends = rawBackends.compactMap { item -> BackendOption? in
            if let dictionary = item as? [String: Any] {
                return BackendOption(json: dictionary)
            }
            if let string = item as? String, !string.isEmpty {
                return BackendOption(id: string, label: string)
            }
            return nil
        }

        let rawLogs = jsonArray(json, "logs", "recent_logs")
        let parsedLogs = rawLogs.compactMap { item -> String? in
            if let string = item as? String {
                return string
            }
            if let dictionary = item as? [String: Any] {
                let line = jsonString(dictionary, "line", "text", "message")
                return line.isEmpty ? nil : line
            }
            return nil
        }
        let capabilities = jsonStringArray(json, "capabilities")
        let capabilityDictionary = jsonDict(json, "capabilities")
        let hasListDirs = capabilities.contains("list_dirs") || jsonBool(capabilityDictionary, "list_dirs")

        let resolvedBackend = jsonString(json, "backend", "active_backend", "effective_backend", "agent_backend", "agent_mode")
        self.init(
            id: resolvedSlotID,
            slotId: resolvedSlotID,
            displayName: jsonString(json, "display_name", "name", default: resolvedSlotID),
            role: jsonString(json, "role", "pinned_role", default: "coder"),
            status: jsonString(json, "status", "state", default: "offline"),
            hostName: jsonString(json, "host_name", "hostname", "host"),
            tailscaleIp: jsonString(json, "tailscale_ip"),
            workspace: jsonString(json, "workspace"),
            backend: resolvedBackend,
            defaultBackend: jsonString(json, "default_backend", "recommended_backend"),
            manualBackend: jsonBool(json, "manual_backend", default: !jsonString(json, "pinned_backend").isEmpty),
            isDefaultPlanner: jsonBool(json, "is_default_planner", default: false),
            currentStage: jsonString(json, "current_stage"),
            currentCommand: jsonString(json, "current_command"),
            currentTaskId: jsonOptionalString(json, "current_task_id", "task_id"),
            deviceId: jsonString(json, "device_id"),
            ptyShell: jsonBool(json, "pty_shell", default: false),
            ptyActiveCount: jsonInt(json, "pty_active_count", "active_count", default: 0),
            availableBackends: parsedBackends,
            logs: parsedLogs,
            startedAt: jsonTimestamp(json, "started_at", "connected_at", "created_at"),
            hasListDirs: hasListDirs
        )
    }
}

struct NodeBinding: Identifiable, Hashable {
    var id: String {
        slotId
    }

    var slotId: String
    var role: String
    var backend: String
    var deviceId: String
    var displayName: String
    var workspace: String
    var isDefaultPlanner: Bool
    var spawnLocal: Bool

    init(
        slotId: String,
        role: String = "coder",
        backend: String = "",
        deviceId: String = "",
        displayName: String = "",
        workspace: String = "",
        isDefaultPlanner: Bool = false,
        spawnLocal: Bool = false
    ) {
        self.slotId = slotId
        self.role = role
        self.backend = backend
        self.deviceId = deviceId
        self.displayName = displayName
        self.workspace = workspace
        self.isDefaultPlanner = isDefaultPlanner
        self.spawnLocal = spawnLocal
    }

    init?(json: [String: Any]) {
        let resolvedSlotID = jsonString(json, "slot_id", "id")
        guard !resolvedSlotID.isEmpty else {
            return nil
        }
        self.init(
            slotId: resolvedSlotID,
            role: jsonString(json, "role", default: "coder"),
            backend: jsonString(json, "backend", "active_backend"),
            deviceId: jsonString(json, "device_id"),
            displayName: jsonString(json, "display_name", "name"),
            workspace: jsonString(json, "workspace", "subdir"),
            isDefaultPlanner: jsonBool(json, "is_default_planner", "is_default", "default"),
            spawnLocal: jsonBool(json, "spawn_local", "local")
        )
    }
}

struct LocalWorkspace: Identifiable, Hashable {
    let id: String
    var name: String
    var path: String
    var exists: Bool
    var isGit: Bool
    var createdAt: Double?

    init(
        id: String,
        name: String,
        path: String,
        exists: Bool = true,
        isGit: Bool = false,
        createdAt: Double? = nil
    ) {
        self.id = id
        self.name = name
        self.path = path
        self.exists = exists
        self.isGit = isGit
        self.createdAt = createdAt
    }

    init?(json: [String: Any]) {
        let resolvedPath = jsonString(json, "path", "workspace_path")
        guard !resolvedPath.isEmpty else {
            return nil
        }
        self.init(
            id: jsonString(json, "id", default: resolvedPath),
            name: jsonString(json, "name", "label", default: workspaceLabel(resolvedPath)),
            path: resolvedPath,
            exists: jsonBool(json, "exists", default: true),
            isGit: jsonBool(json, "is_git", "isGit", default: false),
            createdAt: jsonTimestamp(json, "created_at")
        )
    }
}

struct DesktopDir: Identifiable, Hashable {
    let id: String
    var name: String
    var path: String

    init(id: String, name: String, path: String) {
        self.id = id
        self.name = name
        self.path = path
    }

    init?(json: [String: Any]) {
        let resolvedPath = jsonString(json, "path", "id")
        guard !resolvedPath.isEmpty else {
            return nil
        }
        self.init(
            id: jsonString(json, "id", default: resolvedPath),
            name: jsonString(json, "name", "label", default: workspaceLabel(resolvedPath)),
            path: resolvedPath
        )
    }
}

// MARK: - Chat and pipeline models

struct ChatMessage: Identifiable, Hashable {
    let id: String
    var chatId: String
    var role: String
    var content: String
    var brain: String
    var createdAt: Double?

    init(
        id: String = UUID().uuidString,
        chatId: String = "",
        role: String,
        content: String,
        brain: String = "",
        createdAt: Double? = nil
    ) {
        self.id = id
        self.chatId = chatId
        self.role = role
        self.content = content
        self.brain = brain
        self.createdAt = createdAt
    }

    init?(json: [String: Any]) {
        let resolvedID = jsonString(json, "id", "message_id", default: UUID().uuidString)
        self.init(
            id: resolvedID,
            chatId: jsonString(json, "chat_id", "chatId"),
            role: jsonString(json, "role", default: "assistant"),
            content: jsonString(json, "content", "text"),
            brain: jsonString(json, "brain", "backend"),
            createdAt: jsonTimestamp(json, "created_at", "timestamp", "ts")
        )
    }
}

struct MasterChat: Identifiable, Hashable {
    let id: String
    var title: String
    var brain: String
    var workspacePath: String
    var externalSessionId: String
    var messageCount: Int
    var createdAt: Double?
    var updatedAt: Double?
    var messages: [ChatMessage]
    var permissionMode: String = "review"

    var permissionModeEnum: ChatPermissionMode {
        ChatPermissionMode.from(permissionMode)
    }

    var brainLabel: String {
        switch brain.lowercased() {
        case "agy", "antigravity":
            return "Antigravity CLI (agy)"
        case "codex":
            return "Codex CLI"
        case "gemini":
            return "Gemini CLI"
        default:
            return brain
        }
    }

    init(
        id: String,
        title: String,
        brain: String,
        workspacePath: String = "",
        externalSessionId: String = "",
        messageCount: Int = 0,
        createdAt: Double? = nil,
        updatedAt: Double? = nil,
        messages: [ChatMessage] = [],
        permissionMode: String = "review"
    ) {
        self.id = id
        self.title = title
        self.brain = brain
        self.workspacePath = workspacePath
        self.externalSessionId = externalSessionId
        self.messageCount = messageCount
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.messages = messages
        self.permissionMode = permissionMode
    }

    init?(json: [String: Any]) {
        let resolvedID = jsonString(json, "id", "chat_id")
        guard !resolvedID.isEmpty else {
            return nil
        }
        let rawMessages = jsonArray(json, "messages")
        let parsedMessages = rawMessages.compactMap { ($0 as? [String: Any]).flatMap(ChatMessage.init(json:)) }
        self.init(
            id: resolvedID,
            title: jsonString(json, "title", default: "新对话"),
            brain: jsonString(json, "brain", "backend", default: "codex"),
            workspacePath: jsonString(json, "workspace_path", "workspace"),
            externalSessionId: jsonString(json, "external_session_id", "session_id"),
            messageCount: jsonInt(json, "message_count", "messages_count", default: parsedMessages.count),
            createdAt: jsonTimestamp(json, "created_at"),
            updatedAt: jsonTimestamp(json, "updated_at"),
            messages: parsedMessages,
            permissionMode: jsonString(json, "permission_mode", default: "review")
        )
    }
}

struct PipelineItem: Identifiable, Hashable {
    let id: String
    var requirement: String
    var status: String
    var plannerSlot: String
    var coderSlot: String
    var subtaskCount: Int
    var createdAt: Double?
    var updatedAt: Double?

    init(
        id: String,
        requirement: String,
        status: String,
        plannerSlot: String = "",
        coderSlot: String = "",
        subtaskCount: Int = 0,
        createdAt: Double? = nil,
        updatedAt: Double? = nil
    ) {
        self.id = id
        self.requirement = requirement
        self.status = status
        self.plannerSlot = plannerSlot
        self.coderSlot = coderSlot
        self.subtaskCount = subtaskCount
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    init?(json: [String: Any]) {
        let resolvedID = jsonString(json, "id", "pipeline_id")
        guard !resolvedID.isEmpty else {
            return nil
        }
        self.init(
            id: resolvedID,
            requirement: jsonString(json, "requirement", "title", "name"),
            status: jsonString(json, "status", default: "pending"),
            plannerSlot: jsonString(json, "planner_slot", "planner_slot_id"),
            coderSlot: jsonString(json, "coder_slot", "coder_slot_id"),
            subtaskCount: jsonInt(json, "subtask_count", "subtasks_count", default: 0),
            createdAt: jsonTimestamp(json, "created_at"),
            updatedAt: jsonTimestamp(json, "updated_at")
        )
    }
}

struct PendingReviewItem: Identifiable, Hashable {
    let id: String
    let pipelineId: String
    let pipelineStatus: String
    let requirement: String
    let subtaskId: String
    let title: String
    let description: String
    let acceptance: String
    let coderSlotId: String
    let diff: String
    let testOutput: String
    let attempt: Int
    let reviewPacket: String

    init(
        id: String,
        pipelineId: String,
        pipelineStatus: String,
        requirement: String,
        subtaskId: String,
        title: String,
        description: String,
        acceptance: String,
        coderSlotId: String,
        diff: String,
        testOutput: String,
        attempt: Int,
        reviewPacket: String
    ) {
        self.id = id
        self.pipelineId = pipelineId
        self.pipelineStatus = pipelineStatus
        self.requirement = requirement
        self.subtaskId = subtaskId
        self.title = title
        self.description = description
        self.acceptance = acceptance
        self.coderSlotId = coderSlotId
        self.diff = diff
        self.testOutput = testOutput
        self.attempt = attempt
        self.reviewPacket = reviewPacket
    }

    init?(dict: [String: Any]) {
        let resolvedID = jsonString(dict, "id")
        let resolvedPipelineID = jsonString(dict, "pipeline_id")
        let resolvedSubtaskID = jsonString(dict, "subtask_id")
        guard !resolvedID.isEmpty, !resolvedPipelineID.isEmpty, !resolvedSubtaskID.isEmpty else {
            return nil
        }
        self.init(
            id: resolvedID,
            pipelineId: resolvedPipelineID,
            pipelineStatus: jsonString(dict, "pipeline_status"),
            requirement: jsonString(dict, "requirement"),
            subtaskId: resolvedSubtaskID,
            title: jsonString(dict, "title"),
            description: jsonString(dict, "description"),
            acceptance: jsonString(dict, "acceptance"),
            coderSlotId: jsonString(dict, "coder_slot_id", "assigned_slot"),
            diff: jsonString(dict, "diff"),
            testOutput: jsonString(dict, "test_output"),
            attempt: jsonInt(dict, "attempt", "round"),
            reviewPacket: jsonString(dict, "review_packet")
        )
    }
}

// MARK: - Remote and terminal models

struct RemotePeer: Identifiable, Hashable {
    let id: String
    var slotId: String
    var hostName: String
    var tailscaleIp: String
    var online: Bool
    var workerStatus: String
    var tailscaleOnline: Bool?
    var relay: String
    var direct: Bool?
    var lastSeen: String

    init(
        id: String,
        slotId: String,
        hostName: String,
        tailscaleIp: String,
        online: Bool,
        workerStatus: String,
        tailscaleOnline: Bool? = nil,
        relay: String = "",
        direct: Bool? = nil,
        lastSeen: String = ""
    ) {
        self.id = id
        self.slotId = slotId
        self.hostName = hostName
        self.tailscaleIp = tailscaleIp
        self.online = online
        self.workerStatus = workerStatus
        self.tailscaleOnline = tailscaleOnline
        self.relay = relay
        self.direct = direct
        self.lastSeen = lastSeen
    }

    init?(json: [String: Any]) {
        let resolvedID = jsonString(json, "id", "slot_id", "tailscale_ip", "host_name")
        guard !resolvedID.isEmpty else {
            return nil
        }
        self.init(
            id: resolvedID,
            slotId: jsonString(json, "slot_id"),
            hostName: jsonString(json, "host_name", "hostname", "name", default: resolvedID),
            tailscaleIp: jsonString(json, "tailscale_ip", "ip"),
            online: jsonBool(json, "online"),
            workerStatus: jsonString(json, "worker_status", "status", default: "offline"),
            tailscaleOnline: jsonValue(json, keys: ["tailscale_online"]).flatMap { value in
                if let boolean = value as? Bool {
                    return boolean
                }
                return (value as? NSNumber)?.boolValue
            },
            relay: jsonString(json, "relay"),
            direct: jsonValue(json, keys: ["direct"]).flatMap { value in
                if let boolean = value as? Bool {
                    return boolean
                }
                return (value as? NSNumber)?.boolValue
            },
            lastSeen: jsonString(json, "last_seen")
        )
    }
}

struct RemoteInfo: Identifiable, Hashable {
    var id: String {
        "remote-info"
    }

    var rustdeskInstalled: Bool
    var localRustdeskRunning: Bool
    var macTailscaleIp: String
    var dashboardPort: Int
    var peers: [RemotePeer]

    init(
        rustdeskInstalled: Bool = false,
        localRustdeskRunning: Bool = false,
        macTailscaleIp: String = "",
        dashboardPort: Int = 8000,
        peers: [RemotePeer] = []
    ) {
        self.rustdeskInstalled = rustdeskInstalled
        self.localRustdeskRunning = localRustdeskRunning
        self.macTailscaleIp = macTailscaleIp
        self.dashboardPort = dashboardPort
        self.peers = peers
    }

    init?(json: [String: Any]) {
        let peers = jsonArray(json, "peers").compactMap { ($0 as? [String: Any]).flatMap(RemotePeer.init(json:)) }
        self.init(
            rustdeskInstalled: jsonBool(json, "rustdesk_installed", "rustDeskInstalled"),
            localRustdeskRunning: jsonBool(json, "local_rustdesk_running", "rustdesk_running", "localRustdeskRunning"),
            macTailscaleIp: jsonString(json, "mac_tailscale_ip", "macTailscaleIp"),
            dashboardPort: jsonInt(json, "dashboard_port", "dashboardPort", default: 8000),
            peers: peers
        )
    }
}

struct RemoteProbeResult: Codable, Hashable {
    var host: String
    var port: Int
    var reachable: Bool
    var tcpMs: Int?
    var latencyMs: Int?
    var route: String
    var direct: Bool?
    var checkedAt: Double

    enum CodingKeys: String, CodingKey {
        case host
        case port
        case reachable
        case tcpMs = "tcp_ms"
        case latencyMs = "latency_ms"
        case route
        case direct
        case checkedAt = "checked_at"
    }

    init(
        host: String,
        port: Int,
        reachable: Bool,
        tcpMs: Int? = nil,
        latencyMs: Int? = nil,
        route: String = "",
        direct: Bool? = nil,
        checkedAt: Double = Date().timeIntervalSince1970
    ) {
        self.host = host
        self.port = port
        self.reachable = reachable
        self.tcpMs = tcpMs
        self.latencyMs = latencyMs
        self.route = route
        self.direct = direct
        self.checkedAt = checkedAt
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            host: try container.decode(String.self, forKey: .host),
            port: try container.decodeIfPresent(Int.self, forKey: .port) ?? 21118,
            reachable: try container.decodeIfPresent(Bool.self, forKey: .reachable) ?? false,
            tcpMs: try container.decodeIfPresent(Int.self, forKey: .tcpMs),
            latencyMs: try container.decodeIfPresent(Int.self, forKey: .latencyMs),
            route: try container.decodeIfPresent(String.self, forKey: .route) ?? "",
            direct: try container.decodeIfPresent(Bool.self, forKey: .direct),
            checkedAt: try container.decodeIfPresent(Double.self, forKey: .checkedAt) ?? Date().timeIntervalSince1970
        )
    }

    init?(json: [String: Any]) {
        let host = jsonString(json, "host")
        guard !host.isEmpty else {
            return nil
        }
        self.init(
            host: host,
            port: jsonInt(json, "port", default: 21118),
            reachable: jsonBool(json, "reachable"),
            tcpMs: jsonValue(json, keys: ["tcp_ms"]).flatMap { ($0 as? NSNumber)?.intValue },
            latencyMs: jsonValue(json, keys: ["latency_ms"]).flatMap { ($0 as? NSNumber)?.intValue },
            route: jsonString(json, "route"),
            direct: jsonValue(json, keys: ["direct"]).flatMap { value in
                if let boolean = value as? Bool {
                    return boolean
                }
                return (value as? NSNumber)?.boolValue
            },
            checkedAt: jsonTimestamp(json, "checked_at") ?? Date().timeIntervalSince1970
        )
    }
}

struct CustomRemotePeer: Codable, Identifiable, Hashable {
    var id: String
    var name: String
    var target: String

    init(id: String = UUID().uuidString, name: String, target: String) {
        self.id = id
        self.name = name
        self.target = target
    }
}

struct DuoEvent: Identifiable, Hashable {
    let id: String
    let ts: Double
    let source: String
    let kind: String
    let text: String
    let isError: Bool

    init(
        id: String = UUID().uuidString,
        ts: Double = Date().timeIntervalSince1970,
        source: String,
        kind: String,
        text: String,
        isError: Bool = false
    ) {
        self.id = id
        self.ts = ts
        self.source = source
        self.kind = kind
        self.text = text
        self.isError = isError
    }
}

struct PtySlotState: Identifiable, Hashable {
    var id: String {
        slotId
    }

    var slotId: String
    var sessionId: String?
    var backend: String
    var status: String
    var cwd: String
    var branch: String
    var error: String
    var exitCode: Int?
    var activeCount: Int

    init(
        slotId: String,
        sessionId: String? = nil,
        backend: String = "",
        status: String = "stopped",
        cwd: String = "",
        branch: String = "",
        error: String = "",
        exitCode: Int? = nil,
        activeCount: Int = 0
    ) {
        self.slotId = slotId
        self.sessionId = sessionId
        self.backend = backend
        self.status = status
        self.cwd = cwd
        self.branch = branch
        self.error = error
        self.exitCode = exitCode
        self.activeCount = activeCount
    }

    init?(json: [String: Any]) {
        let slotID = jsonString(json, "slot_id", "slotId")
        guard !slotID.isEmpty else {
            return nil
        }
        self.init(
            slotId: slotID,
            sessionId: jsonOptionalString(json, "session_id", "sessionId"),
            backend: jsonString(json, "backend"),
            status: jsonString(json, "status", default: "stopped"),
            cwd: jsonString(json, "cwd"),
            branch: jsonString(json, "branch"),
            error: jsonString(json, "error"),
            exitCode: jsonValue(json, keys: ["exit_code"]).flatMap { ($0 as? NSNumber)?.intValue },
            activeCount: jsonInt(json, "active_count", default: 0)
        )
    }
}

struct SlotHealthResult: Identifiable, Hashable {
    var id: String {
        summary
    }

    var ok: Bool
    var summary: String
    var raw: String

    init(ok: Bool, summary: String, raw: String) {
        self.ok = ok
        self.summary = summary
        self.raw = raw
    }
}

// MARK: - Utility functions

private let ansiEscapeRegex: NSRegularExpression = {
    let pattern = #"\u001B(?:\[[0-?]*[ -/]*[@-~]|\][^\u0007]*(?:\u0007|\u001B\\))"#
    return try! NSRegularExpression(pattern: pattern, options: [])
}()

func stripAnsi(_ text: String) -> String {
    let range = NSRange(text.startIndex..<text.endIndex, in: text)
    let stripped = ansiEscapeRegex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "")
    return stripped.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
}

func workspaceLabel(_ path: String) -> String {
    let trimmed = path.trimmingCharacters(in: CharacterSet(charactersIn: "/\\"))
    guard !trimmed.isEmpty else {
        return path
    }
    return trimmed.split { character in
        character == "/" || character == "\\"
    }.last.map(String.init) ?? trimmed
}

func slotPrimaryApp(_ slot: AgentSlot) -> String {
    slot.primaryApp
}

func formatEpoch(_ ts: Double?) -> String {
    guard let timestamp = ts else {
        return ""
    }
    let seconds = timestamp > 1e12 ? timestamp / 1000 : timestamp
    let formatter = DateFormatter()
    formatter.dateStyle = .short
    formatter.timeStyle = .short
    return formatter.string(from: Date(timeIntervalSince1970: seconds))
}

func isBuiltinSlot(_ slotId: String) -> Bool {
    ["mac-antigravity", "mac-codex", "mac-gemini"].contains(slotId)
}

// MARK: - Starry White 2.0 theme

enum StarryTheme {
    static let bg = Color(hex: 0xF8FAFC)
    static let sidebarBg = Color(hex: 0xF1F5F9)
    static let card = Color(hex: 0xFFFFFF)
    static let elevated = Color(hex: 0xFFFFFF)
    static let border = Color(hex: 0xE2E8F0)
    static let borderStrong = Color(hex: 0xCBD5E1)
    static let accent = Color(hex: 0x2563EB)
    static let accentSoft = Color(hex: 0xDBEAFE)
    static let textPrimary = Color(hex: 0x0F172A)
    static let textSecondary = Color(hex: 0x475569)
    static let textMuted = Color(hex: 0x94A3B8)
    static let green = Color(hex: 0x16A34A)
    static let greenSoft = Color(hex: 0xDCFCE7)
    static let amber = Color(hex: 0xD97706)
    static let amberSoft = Color(hex: 0xFEF3C7)
    static let rose = Color(hex: 0xE11D48)
    static let roseSoft = Color(hex: 0xFFE4E6)
    static let terminalBg = Color(hex: 0x0B1220)
    static let terminalText = Color(hex: 0xD1FAE5)
}

extension Color {
    init(hex: UInt32, alpha: Double = 1.0) {
        let red = Double((hex >> 16) & 0xFF) / 255.0
        let green = Double((hex >> 8) & 0xFF) / 255.0
        let blue = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: red, green: green, blue: blue, opacity: alpha)
    }
}

struct CliAccount: Identifiable, Hashable {
    let id: String
    let platform: String
    let endpointKind: String
    let accountSource: String
    let relayUrl: String
    let label: String
    let profileDir: String
    let sharesGuiAccount: Bool
    let guiAppName: String
    let isActive: Bool
    let calls: Int
    let failures: Int
    let lastError: String
    let authOk: Bool
    let guiRunning: Bool
    let cliLocked: Bool
    let canRun: Bool
    let lockReason: String

    init?(dict: [String: Any]) {
        guard let id = dict["id"] as? String, !id.isEmpty else { return nil }
        self.id = id
        self.platform = (dict["platform"] as? String) ?? "agy"
        self.endpointKind = (dict["endpoint_kind"] as? String) ?? "cli"
        self.accountSource = (dict["account_source"] as? String) ?? "official"
        self.relayUrl = (dict["relay_url"] as? String) ?? ""
        self.label = (dict["label"] as? String) ?? id
        self.profileDir = (dict["profile_dir"] as? String) ?? ""
        self.sharesGuiAccount = (dict["shares_gui_account"] as? Bool) ?? true
        self.guiAppName = (dict["gui_app_name"] as? String) ?? ""
        self.isActive = (dict["is_active"] as? Bool) ?? false
        self.calls = (dict["calls"] as? Int) ?? 0
        self.failures = (dict["failures"] as? Int) ?? 0
        self.lastError = (dict["last_error"] as? String) ?? ""
        self.authOk = (dict["auth_ok"] as? Bool) ?? false
        self.guiRunning = (dict["gui_running"] as? Bool) ?? false
        self.cliLocked = (dict["cli_locked"] as? Bool) ?? false
        self.canRun = (dict["can_run"] as? Bool) ?? true
        self.lockReason = (dict["lock_reason"] as? String) ?? ""
    }

    var sourceTitle: String {
        accountSource == "relay" ? "中转站" : "官方账号"
    }

    var kindTitle: String {
        endpointKind == "gui" ? "Agent GUI 端" : "Agent CLI 端"
    }

    var platformTitle: String {
        switch platform {
        case "agy": return "Antigravity CLI (agy)"
        case "codex": return "Codex CLI"
        case "claude": return "Claude Code CLI"
        case "gemini": return "Gemini CLI"
        case "codebuddy": return "WorkBuddy CLI"
        default: return platform
        }
    }
}

struct ApiProviderItem: Identifiable, Hashable {
    let id: String
    let name: String
    let baseUrl: String
    let maskedKey: String
    let defaultModel: String
    let enabled: Bool
    let status: String

    init?(dict: [String: Any]) {
        guard let id = dict["id"] as? String, !id.isEmpty else { return nil }
        self.id = id
        self.name = (dict["name"] as? String) ?? id
        self.baseUrl = (dict["base_url"] as? String) ?? ""
        self.maskedKey = (dict["masked_key"] as? String) ?? ""
        self.defaultModel = (dict["default_model"] as? String) ?? ""
        self.enabled = (dict["enabled"] as? Bool) ?? true
        self.status = (dict["status"] as? String) ?? "available"
    }
}
