import Foundation
import SwiftUI
import AppKit
import UniformTypeIdentifiers
import UserNotifications
import AgentGuiBridgeCore

private final class JSONDictBox: @unchecked Sendable {
    let value: [String: Any]

    init(_ value: [String: Any]) {
        self.value = value
    }
}

private extension GuiBridgeInfo {
    init?(json: [String: Any]) {
        let bridgeID = jsonString(json, "bridge_id", "bridgeId")
        guard !bridgeID.isEmpty else {
            return nil
        }
        let lastErrorValue = jsonString(json, "last_error", "lastError")
        self.init(
            bridgeId: bridgeID,
            hostName: jsonString(json, "host_name", "hostName"),
            platform: jsonString(json, "platform", default: "macos"),
            status: jsonString(json, "status", default: "offline"),
            activeJobId: jsonString(json, "active_job_id", "activeJobId").isEmpty
                ? nil
                : jsonString(json, "active_job_id", "activeJobId"),
            permissionState: jsonString(json, "permission_state", "permissionState"),
            lastError: lastErrorValue.isEmpty ? nil : lastErrorValue,
            capabilities: jsonStringArray(json, "capabilities"),
            appProfiles: jsonStringArray(json, "app_profiles", "appProfiles"),
            approvalModes: jsonStringArray(json, "approval_modes", "approvalModes"),
            heartbeatAgeSeconds: (json["heartbeat_age_seconds"] as? NSNumber)?.doubleValue
                ?? (json["heartbeatAgeSeconds"] as? NSNumber)?.doubleValue
        )
    }
}

@MainActor final class WorkbenchStore: ObservableObject {
    // MARK: - Published state

    @Published var connectionState: ConnectionState = .connecting
    @Published var backendManaged: Bool = false
    @Published var lastError: String = ""
    @Published var selectedTab: WorkbenchTab = .cliDirect
    @Published var cliSubMode: CliSubMode = .chat
    @Published var slots: [AgentSlot] = []
    @Published var bindings: [NodeBinding] = []
    @Published var defaultPlanner: String = ""
    @Published var backendsCatalog: [BackendOption] = []
    @Published var workspaces: [LocalWorkspace] = []
    @Published var desktopDirs: [DesktopDir] = []
    @Published var chats: [MasterChat] = []
    @Published var selectedChatId: String?
    @Published var selectedChat: MasterChat?
    @Published var thinkingChatIds: Set<String> = []
    @Published var pipelines: [PipelineItem] = []
    @Published var remoteInfo = RemoteInfo()
    @Published var remoteProbes: [String: RemoteProbeResult] = [:]
    @Published var backupRustDeskIDs: [String: String] = [:]
    @Published var lastConnectedAt: [String: Double] = [:]
    @Published var customPeers: [CustomRemotePeer] = []
    @Published var duoSourceId: String = ""
    @Published var duoTargetIds: [String] = []
    @Published var duoEvents: [DuoEvent] = []
    @Published var selectedWorkspace: String = ""
    @Published var selectedSlotId: String = ""
    @Published var ptyBuffers: [String: String] = [:]
    @Published var ptyStates: [String: PtySlotState] = [:]
    @Published var toastMessage: String?
    @Published var toastIsError: Bool = false
    @Published var showCommandPalette: Bool = false
    @Published var showAddAgentSheet: Bool = false
    @Published var addAgentInitialRole: String = "coder"
    @Published var detailSlotId: String?
    @Published var workspaceModalChat: MasterChat?
    @Published var renameChatTarget: MasterChat?
    @Published var cliAccounts: [CliAccount] = []
    @Published var apiProviders: [ApiProviderItem] = []
    @Published var pendingReviews: [PendingReviewItem] = []
    @Published var showPendingReviewsSheet: Bool = false
    @Published var guiBridges: [GuiBridgeInfo] = []
    @Published var guiBridgeCoordinator: BridgeCoordinator?
    @Published var lastGuiJobMessage: String = ""

    @Published var repoPath: String {
        didSet {
            UserDefaults.standard.set(repoPath, forKey: Self.repoPathKey)
        }
    }

    @Published var autoStartBackend: Bool {
        didSet {
            UserDefaults.standard.set(autoStartBackend, forKey: Self.autoStartBackendKey)
        }
    }

    @Published private(set) var port: Int = 8000
    @Published private(set) var hasHubToken: Bool = false

    // MARK: - Private state

    private static let repoPathKey = "elysiaWorkAgent.repoPath"
    private static let autoStartBackendKey = "elysiaWorkAgent.autoStartBackend"
    private static let customPeersKey = "elysiaWorkAgent.customPeers"
    private static let backupRustDeskIDsKey = "elysiaWorkAgent.backupRustDeskIDs"

    private var hubToken = ""
    private var localWorkspaceFromEnv = ""
    private var managedProcess: Process?
    private var webSocketTask: URLSessionWebSocketTask?
    private var receiveTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var toastToken = UUID()
    private var chatCache: [String: MasterChat] = [:]
    private var chatLoadGeneration: Int = 0
    private var notifiedReviewIDs: Set<String> = []

    private enum StoreError: LocalizedError {
        case invalidURL
        case invalidResponse
        case http(status: Int, message: String)
        case message(String)

        var errorDescription: String? {
            switch self {
            case .invalidURL:
                return "服务地址无效"
            case .invalidResponse:
                return "服务返回了无效数据"
            case let .http(status, message):
                if message.isEmpty {
                    return "请求失败（\(status)）"
                }
                return message
            case let .message(message):
                return message
            }
        }
    }

    // MARK: - Initialization

    init() {
        let defaultPath = NSHomeDirectory() + "/Desktop/多agent用户平台"
        self.repoPath = UserDefaults.standard.string(forKey: Self.repoPathKey) ?? defaultPath
        self.autoStartBackend = UserDefaults.standard.object(forKey: Self.autoStartBackendKey) as? Bool ?? true
        self.selectedWorkspace = UserDefaults.standard.string(forKey: "elysiaWorkAgent.selectedWorkspace") ?? ""
        self.customPeers = Self.decodeCustomPeers()
        self.backupRustDeskIDs = UserDefaults.standard.dictionary(forKey: Self.backupRustDeskIDsKey) as? [String: String] ?? [:]
    }

    // MARK: - Computed helpers for views

    var plannerSlots: [AgentSlot] {
        sortedOnlineFirst(slots.filter { $0.role == "planner" || $0.role == "reviewer" })
    }

    var coderSlots: [AgentSlot] {
        sortedOnlineFirst(slots.filter { $0.role == "coder" || $0.role == "general" })
    }

    var offlineItems: [AgentSlot] {
        var items = slots.filter { !$0.isOnline }
        let knownIDs = Set(items.map(\.slotId) + slots.map(\.slotId))
        for binding in bindings where !knownIDs.contains(binding.slotId) {
            items.append(
                AgentSlot(
                    id: binding.slotId,
                    slotId: binding.slotId,
                    displayName: binding.displayName,
                    role: binding.role,
                    status: "offline",
                    workspace: binding.workspace,
                    backend: binding.backend,
                    manualBackend: !binding.backend.isEmpty,
                    isDefaultPlanner: binding.isDefaultPlanner,
                    deviceId: binding.deviceId
                )
            )
        }
        return items
    }

    var onlineSlots: [AgentSlot] {
        slots.filter(\.isOnline)
    }

    var guiBridgeTargets: [GuiBridgeTargetItem] {
        let displayNames = [
            "codex": "mac-codex-gui",
            "chatgpt": "mac-chatgpt-gui",
            "antigravity": "mac-antigravity-gui"
        ]
        let targets = guiBridges
            .filter(\.isOnline)
            .flatMap { bridge -> [GuiBridgeTargetItem] in
                bridge.appProfiles.compactMap { profile -> GuiBridgeTargetItem? in
                    let normalizedProfile = profile.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                    guard let displayName = displayNames[normalizedProfile] else {
                        return nil
                    }
                    return GuiBridgeTargetItem(
                        id: "\(bridge.bridgeId):\(normalizedProfile)",
                        bridgeId: bridge.bridgeId,
                        appProfile: normalizedProfile,
                        displayName: displayName,
                        isOnline: true
                    )
                }
            }
        return targets.isEmpty ? GuiBridgeTargetItem.duoDefaults : targets
    }

    var detailSlot: AgentSlot? {
        guard let detailSlotId else {
            return nil
        }
        return slot(for: detailSlotId)
    }

    var serverURLString: String {
        "http://127.0.0.1:\(port)"
    }

    func pairingQRString(serverURL: String) -> String? {
        let trimmed = serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !trimmed.isEmpty, !hubToken.isEmpty else {
            return nil
        }
        var components = URLComponents()
        components.scheme = "elysia-pair"
        components.host = "pair"
        components.queryItems = [
            URLQueryItem(name: "url", value: trimmed),
            URLQueryItem(name: "token", value: hubToken)
        ]
        return components.string
    }

    func slot(for id: String) -> AgentSlot? {
        slots.first { $0.slotId == id }
    }

    func binding(for slotId: String) -> NodeBinding? {
        bindings.first { $0.slotId == slotId }
    }

    func openTerminal(for slotId: String) {
        guard let slot = slot(for: slotId), slot.hasTerminalBackend else {
            showToast("该节点未检测到可用的本地终端或 CLI", isError: true)
            return
        }
        selectedSlotId = slotId
        selectedTab = .cliDirect
        cliSubMode = .terminal
        if ptyStates[slotId]?.status != "running" {
            Task {
                await startPty(
                    slotId: slotId,
                    backend: slot.matchingTerminalBackend ?? (slot.ptyShell ? "shell" : slot.backend),
                    subdir: selectedChat?.workspacePath ?? selectedWorkspace,
                    useWorktree: false
                )
            }
        }
    }

    // MARK: - Backend lifecycle

    func ensureBackendRunning() async -> Bool {
        if connectionState == .connected {
            return true
        }
        guard autoStartBackend else {
            return false
        }
        await bootstrap()
        return connectionState == .connected
    }

    func bootstrap() async {
        loadEnv()
        connectionState = .connecting
        lastError = ""

        if await healthIsAvailable() {
            connectionState = .connected
            await refreshAll()
            connectWebSocket()
            startEmbeddedGuiBridgeIfNeeded()
            return
        }

        guard autoStartBackend else {
            connectionState = .disconnected
            presentError(StoreError.message("后端未运行"), fallback: "后端未运行")
            return
        }

        connectionState = .startingBackend
        guard startManagedBackend() else {
            connectionState = .disconnected
            presentError(StoreError.message("后端启动失败"), fallback: "后端启动失败")
            return
        }

        for _ in 0..<30 {
            if await healthIsAvailable() {
                connectionState = .connected
                await refreshAll()
                connectWebSocket()
                startEmbeddedGuiBridgeIfNeeded()
                return
            }
            do {
                try await Task.sleep(nanoseconds: 600_000_000)
            } catch {
                break
            }
        }

        connectionState = .disconnected
        presentError(StoreError.message("后端在 18 秒内未就绪"), fallback: "后端在 18 秒内未就绪")
    }

    func stopManagedBackend() {
        guiBridgeCoordinator?.stop()
        guiBridgeCoordinator = nil
        guard backendManaged else {
            return
        }
        managedProcess?.terminate()
        managedProcess = nil
        backendManaged = false
    }

    func reconnectWithSettings(repoPath: String, autoStart: Bool) async {
        self.repoPath = repoPath.trimmingCharacters(in: .whitespacesAndNewlines)
        self.autoStartBackend = autoStart
        disconnectWebSocket()
        stopManagedBackend()
        loadEnv()
        await bootstrap()
    }

    private func startManagedBackend() -> Bool {
        if let process = managedProcess, process.isRunning {
            backendManaged = true
            return true
        }

        let root = expandedRepoPath
        let python = root.appendingPathComponent(".venv/bin/python", isDirectory: false)
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            return false
        }

        let process = Process()
        process.executableURL = python
        process.arguments = ["-B", "-u", "start_local.py"]
        process.currentDirectoryURL = root
        var environment = ProcessInfo.processInfo.environment
        let existingPath = environment["PATH"] ?? ""
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(NSHomeDirectory())/.local/bin:/Applications/Tailscale.app/Contents/MacOS:\(existingPath)"
        process.environment = environment
        process.standardOutput = FileHandle(forWritingAtPath: "/dev/null")
        process.standardError = FileHandle(forWritingAtPath: "/dev/null")

        do {
            try process.run()
        } catch {
            return false
        }
        managedProcess = process
        backendManaged = true
        return true
    }

    private var expandedRepoPath: URL {
        let expanded = (repoPath as NSString).expandingTildeInPath
        return URL(fileURLWithPath: expanded, isDirectory: true)
    }

    // MARK: - Environment loading

    private func loadEnv() {
        var values: [String: String] = [:]
        let environment = ProcessInfo.processInfo.environment
        for key in ["PORT", "HUB_TOKEN", "LOCAL_WORKSPACE"] {
            if let value = environment[key], !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                values[key] = cleanEnvValue(value)
            }
        }

        let candidates = [
            expandedRepoPath.appendingPathComponent(".env"),
            expandedRepoPath.appendingPathComponent("master/.env")
        ]
        for fileURL in candidates where FileManager.default.fileExists(atPath: fileURL.path) {
            guard let text = try? String(contentsOf: fileURL, encoding: .utf8) else {
                continue
            }
            for line in text.split(whereSeparator: \.isNewline) {
                let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty, !trimmed.hasPrefix("#"), let separator = trimmed.firstIndex(of: "=") else {
                    continue
                }
                let key = String(trimmed[..<separator]).trimmingCharacters(in: .whitespacesAndNewlines)
                guard ["PORT", "HUB_TOKEN", "LOCAL_WORKSPACE"].contains(key), values[key] == nil else {
                    continue
                }
                let value = String(trimmed[trimmed.index(after: separator)...])
                values[key] = cleanEnvValue(value)
            }
        }

        let parsedPort = Int(values["PORT"] ?? "") ?? 8000
        port = min(max(parsedPort, 1), 65535)
        hubToken = values["HUB_TOKEN"] ?? ""
        hasHubToken = !hubToken.isEmpty
        localWorkspaceFromEnv = values["LOCAL_WORKSPACE"] ?? ""
        if selectedWorkspace.isEmpty, !localWorkspaceFromEnv.isEmpty {
            selectedWorkspace = localWorkspaceFromEnv
            UserDefaults.standard.set(selectedWorkspace, forKey: "elysiaWorkAgent.selectedWorkspace")
        }
    }

    private func cleanEnvValue(_ value: String) -> String {
        var result = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if result.hasPrefix("\"") && result.hasSuffix("\"") && result.count >= 2 {
            result.removeFirst()
            result.removeLast()
        } else if result.hasPrefix("'") && result.hasSuffix("'") && result.count >= 2 {
            result.removeFirst()
            result.removeLast()
        }
        if let comment = result.firstIndex(of: "#") {
            result = String(result[..<comment]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return result
    }

    // MARK: - Embedded GUI Bridge

    func startEmbeddedGuiBridgeIfNeeded() {
        guard !hubToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }
        guard let masterURL = embeddedGuiBridgeMasterURL,
              isLoopbackHost(urlString: masterURL.absoluteString) else {
            return
        }

        if let coordinator = guiBridgeCoordinator {
            coordinator.refreshAccessibilityStatus()
            if coordinator.connectionState == .disconnected || coordinator.connectionState == .failed {
                coordinator.start()
            }
            return
        }

        var config = loadEmbeddedGuiBridgeConfig() ?? BridgeConfig(
            bridgeId: "bridge-macos-local",
            masterURL: masterURL,
            hubToken: hubToken,
            defaultPermissionMode: .review,
            allowAutoMode: false,
            appProfiles: Self.defaultEmbeddedGuiProfiles()
        )
        config.masterURL = masterURL
        config.hubToken = hubToken
        config.defaultPermissionMode = .review
        config.allowAutoMode = false
        if config.bridgeId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            config.bridgeId = "bridge-macos-local"
        }
        if config.appProfiles.isEmpty {
            config.appProfiles = Self.defaultEmbeddedGuiProfiles()
        }
        guard (try? config.validate()) != nil else {
            lastGuiJobMessage = "GUI Bridge 配置无效，仅允许 loopback Master WebSocket"
            return
        }

        let coordinator = BridgeCoordinator(config: config)
        guiBridgeCoordinator = coordinator
        coordinator.start()
    }

    private var embeddedGuiBridgeMasterURL: URL? {
        guard var components = URLComponents(string: serverURLString),
              isLoopbackHost(urlString: serverURLString) else {
            return nil
        }
        components.scheme = "ws"
        components.path = "/ws/gui-bridge"
        components.query = nil
        return components.url
    }

    private func loadEmbeddedGuiBridgeConfig() -> BridgeConfig? {
        let configURL = expandedRepoPath
            .appendingPathComponent("mac_gui_bridge", isDirectory: true)
            .appendingPathComponent("config.json", isDirectory: false)
        guard FileManager.default.fileExists(atPath: configURL.path),
              let config = try? BridgeConfig.load(from: configURL) else {
            return nil
        }
        return config
    }

    private static func defaultEmbeddedGuiProfiles() -> [AppProfileConfig] {
        [
            AppProfileConfig(appProfile: "chatgpt", bundleIdentifiers: ["com.openai.codex"]),
            AppProfileConfig(appProfile: "codex", bundleIdentifiers: ["com.openai.codex"]),
            AppProfileConfig(appProfile: "antigravity", bundleIdentifiers: ["com.google.antigravity"])
        ]
    }

    // MARK: - WebSocket client

    private func connectWebSocket() {
        reconnectTask?.cancel()
        reconnectTask = nil
        receiveTask?.cancel()
        webSocketTask?.cancel(with: .goingAway, reason: nil)

        var components = URLComponents(string: "ws://127.0.0.1:\(port)/ws/dashboard")
        components?.queryItems = [URLQueryItem(name: "token", value: hubToken)]
        guard let url = components?.url else {
            connectionState = .disconnected
            presentError(StoreError.invalidURL, fallback: "WebSocket 地址无效")
            return
        }

        let task = URLSession.shared.webSocketTask(with: url)
        webSocketTask = task
        task.resume()
        connectionState = .connected
        receiveTask = Task { [weak self, weak task] in
            guard let self, let task else {
                return
            }
            await self.receiveWebSocketMessages(from: task)
        }
    }

    private func disconnectWebSocket() {
        reconnectTask?.cancel()
        reconnectTask = nil
        receiveTask?.cancel()
        receiveTask = nil
        webSocketTask?.cancel(with: .goingAway, reason: nil)
        webSocketTask = nil
        if connectionState == .connected {
            connectionState = .disconnected
        }
    }

    private func scheduleReconnect() {
        guard reconnectTask == nil else {
            return
        }
        reconnectTask = Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: 3_000_000_000)
            } catch {
                return
            }
            guard let self else {
                return
            }
            self.reconnectTask = nil
            guard self.connectionState != .startingBackend else {
                return
            }
            self.connectWebSocket()
        }
    }

    private func receiveWebSocketMessages(from task: URLSessionWebSocketTask) async {
        do {
            while !Task.isCancelled {
                let message = try await task.receive()
                switch message {
                case let .string(text):
                    await handleWebSocketData(Data(text.utf8))
                case let .data(data):
                    await handleWebSocketData(data)
                @unknown default:
                    break
                }
            }
        } catch {
            guard webSocketTask === task else {
                return
            }
            webSocketTask = nil
            connectionState = .disconnected
            scheduleReconnect()
        }
    }

    private func handleWebSocketData(_ data: Data) async {
        guard let box = await decodeJSONDictionary(data) else {
            return
        }
        handleWebSocketEvent(box.value)
    }

    private func handleWebSocketEvent(_ event: [String: Any]) {
        let type = jsonString(event, "type", "event")
        switch type {
        case "snapshot":
            applySnapshot(event)
        case "slot_update", "slot_state", "worker_status":
            let payload = jsonDict(event, "slot", default: event)
            if let slot = AgentSlot(json: payload) {
                upsertSlot(slot, raw: payload)
            }
            if var bindingDictionary = event["binding"] as? [String: Any] {
                if bindingDictionary["slot_id"] == nil {
                    bindingDictionary["slot_id"] = jsonString(event, "slot_id")
                }
                if let binding = NodeBinding(json: bindingDictionary) {
                    upsertBinding(binding)
                }
            } else if containsAny(payload, "pinned_role", "pinned_backend", "is_default_planner"),
                      let binding = NodeBinding(
                        json: [
                            "slot_id": jsonString(payload, "slot_id", "id"),
                            "role": jsonString(payload, "pinned_role", "role", default: "coder"),
                            "backend": jsonString(payload, "pinned_backend"),
                            "display_name": jsonString(payload, "display_name"),
                            "device_id": jsonString(payload, "device_id"),
                            "workspace": jsonString(payload, "workspace"),
                            "is_default_planner": jsonBool(payload, "is_default_planner")
                        ]
                      ) {
                upsertBinding(binding)
            }
            if let planner = event["default_planner"] as? String {
                defaultPlanner = planner
            }
        case "log":
            handleLogEvent(event)
        case "bindings_updated":
            defaultPlanner = jsonString(event, "default_planner")
            Task { [weak self] in
                await self?.loadBindings()
            }
        case "master_chat_message":
            handleMasterChatMessage(event)
        case "pipeline_update", "pipeline_state":
            let payload = jsonDict(event, "pipeline", default: event)
            if let pipeline = PipelineItem(json: payload) {
                upsertPipeline(pipeline)
            }
            if jsonString(payload, "status").lowercased() == "waiting_review" {
                Task { [weak self] in
                    await self?.refreshPendingReviews()
                }
            }
        case "pty_output":
            handlePtyOutput(event)
        case "pty_state":
            handlePtyState(event)
        default:
            break
        }
    }

    private func applySnapshot(_ event: [String: Any]) {
        let parsedSlots = jsonArray(event, "slots").compactMap { ($0 as? [String: Any]).flatMap(AgentSlot.init(json:)) }
        slots = parsedSlots
        let parsedPipelines = jsonArray(event, "pipelines").compactMap { ($0 as? [String: Any]).flatMap(PipelineItem.init(json:)) }
        let pipelinesChanged = pipelines.count != parsedPipelines.count
            || zip(pipelines, parsedPipelines).contains { current, incoming in
                current.id != incoming.id
                    || current.status != incoming.status
                    || current.updatedAt != incoming.updatedAt
            }
        if pipelinesChanged {
            pipelines = parsedPipelines
        }
        backendsCatalog = jsonArray(event, "backends").compactMap { ($0 as? [String: Any]).flatMap(BackendOption.init(json:)) }
        selectedSlotId = selectedSlotId.isEmpty ? slots.first?.slotId ?? "" : selectedSlotId
    }

    private func upsertSlot(_ incoming: AgentSlot, raw: [String: Any]) {
        guard let index = slots.firstIndex(where: { $0.slotId == incoming.slotId }) else {
            slots.append(incoming)
            return
        }
        var merged = incoming
        let old = slots[index]
        if !containsAny(raw, "display_name", "name") {
            merged.displayName = old.displayName
        }
        if !containsAny(raw, "role", "pinned_role") {
            merged.role = old.role
        }
        if !containsAny(raw, "status", "state") {
            merged.status = old.status
        }
        if !containsAny(raw, "host_name", "hostname", "host") {
            merged.hostName = old.hostName
        }
        if !containsAny(raw, "tailscale_ip") {
            merged.tailscaleIp = old.tailscaleIp
        }
        if !containsAny(raw, "workspace") {
            merged.workspace = old.workspace
        }
        if !containsAny(raw, "backend", "active_backend", "effective_backend", "agent_backend", "agent_mode") {
            merged.backend = old.backend
        }
        if !containsAny(raw, "default_backend", "recommended_backend") {
            merged.defaultBackend = old.defaultBackend
        }
        if !containsAny(raw, "manual_backend", "pinned_backend") {
            merged.manualBackend = old.manualBackend
        }
        if !containsAny(raw, "is_default_planner") {
            merged.isDefaultPlanner = old.isDefaultPlanner
        }
        if !containsAny(raw, "current_stage") {
            merged.currentStage = old.currentStage
        }
        if !containsAny(raw, "current_command") {
            merged.currentCommand = old.currentCommand
        }
        if !containsAny(raw, "current_task_id", "task_id") {
            merged.currentTaskId = old.currentTaskId
        }
        if !containsAny(raw, "device_id") {
            merged.deviceId = old.deviceId
        }
        if !containsAny(raw, "pty_shell") {
            merged.ptyShell = old.ptyShell
        }
        if !containsAny(raw, "pty_active_count", "active_count") {
            merged.ptyActiveCount = old.ptyActiveCount
        }
        if !containsAny(raw, "backends", "available_backends", "effective_backends", "agent_backends") {
            merged.availableBackends = old.availableBackends
        }
        if !containsAny(raw, "logs", "recent_logs") {
            merged.logs = old.logs
        }
        if !containsAny(raw, "started_at", "connected_at", "created_at") {
            merged.startedAt = old.startedAt
        }
        if !containsAny(raw, "capabilities") {
            merged.hasListDirs = old.hasListDirs
        }
        slots[index] = merged
    }

    private func containsAny(_ dictionary: [String: Any], _ keys: String...) -> Bool {
        keys.contains { dictionary[$0] != nil }
    }

    private func upsertBinding(_ incoming: NodeBinding) {
        if let index = bindings.firstIndex(where: { $0.slotId == incoming.slotId }) {
            bindings[index] = incoming
        } else {
            bindings.append(incoming)
        }
        if incoming.isDefaultPlanner {
            defaultPlanner = incoming.slotId
        }
    }

    private func handleLogEvent(_ event: [String: Any]) {
        let slotID = jsonString(event, "slot_id")
        guard !slotID.isEmpty else {
            return
        }
        let line = stripAnsi(jsonString(event, "line", "text", "message", "data"))
        guard !line.isEmpty else {
            return
        }
        if let index = slots.firstIndex(where: { $0.slotId == slotID }) {
            slots[index].logs = Array((slots[index].logs + [line]).suffix(80))
        } else if let fallback = AgentSlot(json: ["slot_id": slotID, "logs": [line]]) {
            slots.append(fallback)
        }
        if slotID == duoSourceId || duoTargetIds.contains(slotID) {
            duoEvents.append(
                DuoEvent(
                    source: slotID,
                    kind: "log",
                    text: line
                )
            )
            duoEvents = Array(duoEvents.suffix(200))
        }
    }

    private func handleMasterChatMessage(_ event: [String: Any]) {
        let messageDictionary = jsonDict(event, "message", default: event)
        guard let message = ChatMessage(json: messageDictionary), !message.chatId.isEmpty else {
            return
        }
        if let chatDictionary = event["chat"] as? [String: Any], let summary = MasterChat(json: chatDictionary) {
            upsertChat(summary)
        }
        if var cachedChat = chatCache[message.chatId] {
            if let index = cachedChat.messages.firstIndex(where: { $0.id == message.id }) {
                cachedChat.messages[index] = message
            } else {
                cachedChat.messages.append(message)
            }
            cachedChat.messageCount = max(cachedChat.messageCount, cachedChat.messages.count)
            chatCache[message.chatId] = cachedChat
            upsertChat(cachedChat)
            if selectedChat?.id == message.chatId {
                selectedChat = cachedChat
            }
        } else if selectedChat?.id == message.chatId {
            var chat = selectedChat
            if let index = chat?.messages.firstIndex(where: { $0.id == message.id }) {
                chat?.messages[index] = message
            } else {
                chat?.messages.append(message)
            }
            if let chat {
                var updatedChat = chat
                updatedChat.messageCount = max(updatedChat.messageCount, updatedChat.messages.count)
                chatCache[message.chatId] = updatedChat
                upsertChat(updatedChat)
                selectedChat = updatedChat
            }
        }
        if message.role.lowercased() == "assistant" || message.role.lowercased() == "system" {
            thinkingChatIds.remove(message.chatId)
        }
    }

    private func upsertChat(_ incoming: MasterChat) {
        var merged = incoming
        if let cached = chatCache[incoming.id], merged.messages.isEmpty, !cached.messages.isEmpty {
            merged.messages = cached.messages
            merged.messageCount = max(merged.messageCount, cached.messageCount)
        }
        if let index = chats.firstIndex(where: { $0.id == incoming.id }) {
            let old = chats[index]
            if merged.messages.isEmpty, !old.messages.isEmpty {
                merged.messages = old.messages
                merged.messageCount = max(merged.messageCount, old.messageCount)
            }
            chats[index] = merged
        } else {
            chats.insert(merged, at: 0)
        }
        chatCache[merged.id] = merged
    }

    private func upsertPipeline(_ incoming: PipelineItem) {
        if let index = pipelines.firstIndex(where: { $0.id == incoming.id }) {
            pipelines[index] = incoming
        } else {
            pipelines.insert(incoming, at: 0)
        }
    }

    private func handlePtyOutput(_ event: [String: Any]) {
        let slotID = jsonString(event, "slot_id")
        guard !slotID.isEmpty else {
            return
        }
        let text = stripAnsi(jsonString(event, "text", "data"))
        guard !text.isEmpty else {
            return
        }
        let existing = ptyBuffers[slotID] ?? ""
        ptyBuffers[slotID] = String((existing + text).suffix(60_000))
    }

    private func handlePtyState(_ event: [String: Any]) {
        let payload = jsonDict(event, "pty_state", "state", default: event)
        if let state = PtySlotState(json: payload) {
            ptyStates[state.slotId] = state
            if let index = slots.firstIndex(where: { $0.slotId == state.slotId }) {
                slots[index].ptyActiveCount = state.activeCount
            }
        }
    }

    // MARK: - REST loading

    func refreshAll() async {
        async let stateTask = refreshState()
        async let bindingsTask = loadBindings()
        async let workspacesTask = loadWorkspaces()
        async let chatsTask = loadChats()
        async let desktopDirsTask = loadDesktopDirs()
        async let remoteInfoTask = loadRemoteInfo()
        async let guiBridgesTask = refreshGuiBridges()

        await stateTask
        await bindingsTask
        await workspacesTask
        await chatsTask
        await desktopDirsTask
        await remoteInfoTask
        await guiBridgesTask
        await refreshPendingReviews()
    }

    func refreshGuiBridges() async {
        do {
            let response = try await requestJSON(path: "/api/gui-bridges", method: "GET")
            guiBridges = jsonArray(response, "bridges").compactMap { value in
                guard let dictionary = value as? [String: Any] else {
                    return nil
                }
                return GuiBridgeInfo(json: dictionary)
            }
        } catch {
            lastGuiJobMessage = "刷新 GUI Bridge 状态失败：\(redacted(error.localizedDescription))"
        }
    }

    func submitGuiBridgeMessage(bridgeId: String, appProfile: String, prompt: String) async {
        let trimmedPrompt = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedBridgeID = bridgeId.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedProfile = appProfile.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmedPrompt.isEmpty else {
            recordGuiJobMessage("GUI Bridge 未发送：提示内容为空", source: trimmedBridgeID, isError: true)
            return
        }
        guard !trimmedBridgeID.isEmpty, !normalizedProfile.isEmpty else {
            recordGuiJobMessage("GUI Bridge 未发送：目标 Bridge 或 appProfile 无效", source: trimmedBridgeID, isError: true)
            return
        }

        do {
            let response = try await requestJSON(
                path: "/api/gui-bridges/jobs",
                method: "POST",
                body: [
                    "bridge_id": trimmedBridgeID,
                    "target": ["app_profile": normalizedProfile],
                    "prompt": trimmedPrompt,
                    "permission_mode": PermissionMode.review.rawValue,
                    "requires_user_approval": true,
                    "timeout_seconds": 120,
                    "idempotency_key": UUID().uuidString
                ]
            )
            let job = jsonDict(response, "job")
            let jobID = jsonString(job, "job_id", default: "未知")
            let status = jsonString(job, "status", default: "pending_approval")
            let duplicate = jsonBool(response, "duplicate")
            let duplicateText = duplicate ? "（幂等键已存在，复用原任务）" : ""
            recordGuiJobMessage(
                "GUI Bridge 任务已提交：\(jobID)，\(normalizedProfile)，状态 \(status)\(duplicateText)",
                source: trimmedBridgeID,
                isError: false
            )
        } catch {
            let message = guiBridgeErrorMessage(error)
            recordGuiJobMessage("GUI Bridge 提交失败：\(message)", source: trimmedBridgeID, isError: true)
        }
    }

    func cancelGuiBridgeJob(jobId: String) async {
        let trimmedJobID = jobId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedJobID.isEmpty else {
            return
        }
        do {
            let response = try await requestJSON(
                path: "/api/gui-bridges/jobs/\(pathComponent(trimmedJobID))/cancel",
                method: "POST",
                body: ["reason": "user_cancelled"]
            )
            let job = jsonDict(response, "job")
            let status = jsonString(job, "status", default: "cancelled")
            recordGuiJobMessage(
                "GUI Bridge 任务已取消：\(trimmedJobID)，状态 \(status)",
                source: jsonString(job, "bridge_id", default: "GUI Bridge"),
                isError: false
            )
        } catch {
            let message = guiBridgeErrorMessage(error)
            recordGuiJobMessage("GUI Bridge 取消失败：\(message)", source: "GUI Bridge", isError: true)
        }
    }

    private func recordGuiJobMessage(_ message: String, source: String, isError: Bool) {
        let safeMessage = redacted(message)
        lastGuiJobMessage = safeMessage
        duoEvents.append(
            DuoEvent(
                source: source.isEmpty ? "GUI Bridge" : source,
                kind: "gui-bridge",
                text: safeMessage,
                isError: isError
            )
        )
        duoEvents = Array(duoEvents.suffix(200))
        showToast(safeMessage, isError: isError)
    }

    private func guiBridgeErrorMessage(_ error: Error) -> String {
        if let storeError = error as? StoreError {
            return storeError.localizedDescription
        }
        return redacted(error.localizedDescription)
    }

    func refreshPendingReviews() async {
        do {
            let response = try await requestJSON(path: "/api/reviews/pending", method: "GET")
            let loaded = jsonArray(response, "reviews", "pending_reviews").compactMap {
                ($0 as? [String: Any]).flatMap(PendingReviewItem.init(dict:))
            }
            pendingReviews = loaded

            let currentIDs = Set(loaded.map(\.id))
            notifiedReviewIDs.formIntersection(currentIDs)
            let newItems = loaded.filter { notifiedReviewIDs.insert($0.id).inserted }
            guard !newItems.isEmpty else {
                return
            }

            let center = UNUserNotificationCenter.current()
            let settings = await center.notificationSettings()
            if settings.authorizationStatus == .notDetermined {
                _ = try? await center.requestAuthorization(options: [.alert, .sound])
            }
            let updatedSettings = await center.notificationSettings()
            guard updatedSettings.authorizationStatus == .authorized || updatedSettings.authorizationStatus == .provisional else {
                return
            }
            for item in newItems {
                let content = UNMutableNotificationContent()
                content.title = "待审查任务"
                content.subtitle = item.title.isEmpty ? "子任务待审查" : item.title
                content.body = item.requirement.isEmpty ? "流水线有新的待审查任务" : item.requirement
                content.sound = .default
                let identifier = "pending-review-(item.id)"
                    .replacingOccurrences(of: "/", with: "-")
                let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
                try? await center.add(request)
            }
        } catch {
            presentError(error, fallback: "加载待审查任务失败")
        }
    }

    func copyReviewPacket(_ item: PendingReviewItem) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(item.reviewPacket, forType: .string)
        showToast("已复制审查包")
    }

    func sendReviewPacketToPlanner(_ item: PendingReviewItem) async {
        let chat: MasterChat?
        if let selectedChat {
            chat = selectedChat
        } else {
            chat = await createChat(
                brain: "antigravity",
                title: "Planner 审查交接",
                workspacePath: selectedWorkspace.isEmpty ? nil : selectedWorkspace
            )
        }
        guard let chat else {
            return
        }
        selectedTab = .cliDirect
        cliSubMode = .chat
        await sendChatMessage(chatId: chat.id, content: item.reviewPacket, subdir: selectedWorkspace)
        showPendingReviewsSheet = false
        showToast("已送入 Planner 对话")
    }

    func submitReviewDecision(_ item: PendingReviewItem, decision: String, feedback: String = "") async {
        do {
            _ = try await requestJSON(
                path: "/api/pipelines/\(pathComponent(item.pipelineId))/subtasks/\(pathComponent(item.subtaskId))/review",
                method: "POST",
                body: [
                    "decision": decision,
                    "feedback": feedback,
                    "reviewer_slot": "mac-antigravity"
                ]
            )
            await refreshPendingReviews()
            await refreshState()
            showToast(decision.uppercased() == "PASS" ? "审查已通过" : "已打回审查任务")
        } catch {
            presentError(error, fallback: "提交审查结果失败")
        }
    }

    private func refreshState() async {
        do {
            let snapshot = try await requestJSON(path: "/api/state")
            applySnapshot(snapshot)
        } catch {
            presentError(error, fallback: "刷新状态失败")
        }
    }

    func loadBindings() async {
        do {
            let response = try await requestJSON(path: "/api/bindings")
            bindings = jsonArray(response, "bindings").compactMap { ($0 as? [String: Any]).flatMap(NodeBinding.init(json:)) }
            defaultPlanner = jsonString(response, "default_planner")
        } catch {
            presentError(error, fallback: "加载节点绑定失败")
        }
    }

    func loadWorkspaces() async {
        do {
            let response = try await requestJSON(path: "/api/workspaces")
            workspaces = jsonArray(response, "workspaces").compactMap { ($0 as? [String: Any]).flatMap(LocalWorkspace.init(json:)) }
        } catch {
            presentError(error, fallback: "加载工作区失败")
        }
    }

    func loadDesktopDirs() async {
        let preferredIDs = ["mac-antigravity", "mac-codex", "mac-gemini"]
        var candidates = preferredIDs
        candidates.append(contentsOf: slots.filter { $0.isOnline && $0.hasListDirs }.map(\.slotId))
        var seen = Set<String>()
        candidates = candidates.filter { seen.insert($0).inserted }

        for slotID in candidates {
            do {
                let response = try await requestJSON(path: "/api/slots/\(pathComponent(slotID))/dirs")
                desktopDirs = jsonArray(response, "dirs").compactMap { ($0 as? [String: Any]).flatMap(DesktopDir.init(json:)) }
                return
            } catch {
                continue
            }
        }
        desktopDirs = []
    }

    func loadChats() async {
        do {
            let response = try await requestJSON(path: "/api/chats")
            var loadedChats = jsonArray(response, "chats").compactMap { ($0 as? [String: Any]).flatMap(MasterChat.init(json:)) }
            for index in loadedChats.indices {
                let chat = loadedChats[index]
                if let cached = chatCache[chat.id], loadedChats[index].messages.isEmpty, !cached.messages.isEmpty {
                    loadedChats[index].messages = cached.messages
                    loadedChats[index].messageCount = max(loadedChats[index].messageCount, cached.messageCount)
                }
                chatCache[chat.id] = loadedChats[index]
            }
            chats = loadedChats
            if let selectedChatId, chats.contains(where: { $0.id == selectedChatId }) {
                await loadChat(selectedChatId)
            } else if let first = chats.first {
                selectedChatId = first.id
                await loadChat(first.id)
            } else {
                selectedChatId = nil
                selectedChat = nil
            }
        } catch {
            presentError(error, fallback: "加载对话列表失败")
        }
    }

    func selectChat(_ chat: MasterChat) {
        selectedChatId = chat.id
        selectedChat = chatCache[chat.id] ?? chat
        if !chat.workspacePath.isEmpty {
            selectedWorkspace = chat.workspacePath
        }
        chatLoadGeneration += 1
        let gen = chatLoadGeneration
        let id = chat.id
        Task { [weak self] in
            await self?.loadChat(id, generation: gen)
        }
    }

    func loadChat(_ chatId: String, generation: Int? = nil) async {
        do {
            let response = try await requestJSON(path: "/api/chats/\(pathComponent(chatId))")
            guard let dictionary = response["chat"] as? [String: Any], let chat = MasterChat(json: dictionary) else {
                throw StoreError.invalidResponse
            }
            chatCache[chat.id] = chat
            upsertChat(chat)
            if (generation == nil && selectedChatId == chatId)
                || (generation != nil && generation == chatLoadGeneration)
                || selectedChatId == nil {
                selectedChatId = chat.id
                selectedChat = chat
                if !chat.workspacePath.isEmpty {
                    selectedWorkspace = chat.workspacePath
                }
            }
        } catch {
            presentError(error, fallback: "加载聊天失败")
        }
    }

    func loadRemoteInfo() async {
        do {
            let response = try await requestJSON(path: "/api/remote/info")
            remoteInfo = RemoteInfo(json: response) ?? RemoteInfo()
        } catch {
            presentError(error, fallback: "加载远程设备失败")
        }
    }

    // MARK: - Chat actions

    func createChat(brain: String, title: String? = nil, workspacePath: String? = nil) async -> MasterChat? {
        var body: [String: Any] = ["brain": brain]
        if let title {
            body["title"] = title
        }
        if let workspacePath {
            body["workspace_path"] = workspacePath
        }
        do {
            let response = try await requestJSON(path: "/api/chats", method: "POST", body: body)
            guard let dictionary = response["chat"] as? [String: Any], let chat = MasterChat(json: dictionary) else {
                throw StoreError.invalidResponse
            }
            chatCache[chat.id] = chat
            upsertChat(chat)
            chatLoadGeneration += 1
            selectedChatId = chat.id
            selectedChat = chat
            return chat
        } catch {
            presentError(error, fallback: "创建聊天失败")
            return nil
        }
    }

    func renameChat(_ chat: MasterChat, title: String) async {
        do {
            let response = try await requestJSON(
                path: "/api/chats/\(pathComponent(chat.id))",
                method: "PATCH",
                body: ["title": title]
            )
            if let dictionary = response["chat"] as? [String: Any], let updated = MasterChat(json: dictionary) {
                chatCache[updated.id] = updated
                upsertChat(updated)
                if selectedChat?.id == updated.id {
                    selectedChat = updated
                }
            }
        } catch {
            presentError(error, fallback: "重命名失败")
        }
    }

    func deleteChat(_ chat: MasterChat) async {
        do {
            _ = try await requestJSON(path: "/api/chats/\(pathComponent(chat.id))", method: "DELETE", body: [:])
            chatCache.removeValue(forKey: chat.id)
            chatLoadGeneration += 1
            chats.removeAll { $0.id == chat.id }
            if selectedChat?.id == chat.id {
                selectedChat = nil
                selectedChatId = chats.first?.id
                if let nextID = selectedChatId {
                    await loadChat(nextID)
                }
            }
        } catch {
            presentError(error, fallback: "删除聊天失败")
        }
    }

    func bindChatWorkspace(_ chat: MasterChat, path: String) async {
        do {
            let response = try await requestJSON(
                path: "/api/chats/\(pathComponent(chat.id))",
                method: "PATCH",
                body: ["workspace_path": path]
            )
            if !path.isEmpty {
                selectedWorkspace = path
            }
            if let dictionary = response["chat"] as? [String: Any], let updated = MasterChat(json: dictionary) {
                chatCache[updated.id] = updated
                upsertChat(updated)
                if selectedChat?.id == updated.id {
                    selectedChat = updated
                }
            }
        } catch {
            presentError(error, fallback: "绑定工作区失败")
        }
    }

    func updateChatPermissionMode(_ chat: MasterChat, mode: ChatPermissionMode) async {
        do {
            let response = try await requestJSON(
                path: "/api/chats/\(pathComponent(chat.id))",
                method: "PATCH",
                body: ["permission_mode": mode.rawValue]
            )
            if let dictionary = response["chat"] as? [String: Any], let updated = MasterChat(json: dictionary) {
                chatCache[updated.id] = updated
                upsertChat(updated)
                if selectedChat?.id == updated.id {
                    selectedChat = updated
                }
                showToast("已切换权限模式：\(mode.title)")
            }
        } catch {
            presentError(error, fallback: "切换权限模式失败")
        }
    }

    func sendChatMessage(chatId: String, content: String, subdir: String? = nil) async {
        let trimmed = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return
        }
        thinkingChatIds.insert(chatId)
        var body: [String: Any] = [
            "content": trimmed,
            "auto_reply": true,
            "permission_mode": chatCache[chatId]?.permissionMode ?? selectedChat?.permissionMode ?? "review"
        ]
        if let subdir {
            body["subdir"] = subdir
        }
        do {
            let response = try await requestJSON(
                path: "/api/chats/\(pathComponent(chatId))/messages",
                method: "POST",
                body: body
            )
            if let dictionary = response["message"] as? [String: Any], let message = ChatMessage(json: dictionary) {
                appendMessageIfNeeded(message)
            }
            if jsonString(response, "status") == "waiting_bridge", let reply = response["reply"] as? String, !reply.isEmpty {
                let message = ChatMessage(chatId: chatId, role: "system", content: reply, brain: selectedChat?.brain ?? "antigravity")
                appendMessageIfNeeded(message)
                thinkingChatIds.remove(chatId)
            } else if jsonString(response, "status") != "auto_replying" {
                thinkingChatIds.remove(chatId)
            } else {
                // Safety timeout: never leave the UI spinner stuck if MCP/CLI hangs or WS drops.
                Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 190_000_000_000)
                    guard let self, self.thinkingChatIds.contains(chatId) else { return }
                    self.thinkingChatIds.remove(chatId)
                    await self.loadChat(chatId)
                }
            }
        } catch {
            thinkingChatIds.remove(chatId)
            presentError(error, fallback: "发送消息失败")
        }
    }

    private func appendMessageIfNeeded(_ message: ChatMessage) {
        var chat = chatCache[message.chatId]
            ?? (selectedChat?.id == message.chatId ? selectedChat : nil)
            ?? chats.first(where: { $0.id == message.chatId })
        if let selectedChat, selectedChat.id == message.chatId, selectedChat.messages.count > (chat?.messages.count ?? 0) {
            chat = selectedChat
        }
        if let listChat = chats.first(where: { $0.id == message.chatId }), listChat.messages.count > (chat?.messages.count ?? 0) {
            chat = listChat
        }
        guard var chat else {
            return
        }
        if !chat.messages.contains(where: { $0.id == message.id }) {
            chat.messages.append(message)
        }
        chat.messageCount = max(chat.messageCount, chat.messages.count)
        chatCache[message.chatId] = chat
        upsertChat(chat)
        if selectedChat?.id == message.chatId {
            selectedChat = chat
        }
    }

    func pickLocalFolder(bindChat: MasterChat? = nil) async {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else {
            return
        }
        do {
            let response = try await requestJSON(path: "/api/workspaces", method: "POST", body: ["path": url.path])
            if let dictionary = response["workspace"] as? [String: Any], let workspace = LocalWorkspace(json: dictionary) {
                await loadWorkspaces()
                selectedWorkspace = workspace.path
                UserDefaults.standard.set(selectedWorkspace, forKey: "elysiaWorkAgent.selectedWorkspace")
                if let bindChat {
                    await bindChatWorkspace(bindChat, path: workspace.path)
                }
            }
        } catch {
            presentError(error, fallback: "引入工作区失败")
        }
    }

    func removeWorkspace(_ workspace: LocalWorkspace) async {
        do {
            _ = try await requestJSON(path: "/api/workspaces/\(pathComponent(workspace.id))", method: "DELETE", body: [:])
            workspaces.removeAll { $0.id == workspace.id }
            if selectedWorkspace == workspace.path {
                selectedWorkspace = ""
            }
        } catch {
            presentError(error, fallback: "移除工作区失败")
        }
    }

    // MARK: - Binding and worker actions

    func createBinding(
        slotId: String,
        displayName: String,
        role: String,
        backend: String,
        mode: String,
        subdir: String,
        setDefault: Bool
    ) async -> String? {
        let body: [String: Any] = [
            "slot_id": slotId,
            "display_name": displayName,
            "role": role,
            "backend": backend,
            "mode": mode,
            "subdir": subdir,
            "set_default_planner": setDefault
        ]
        do {
            let response = try await requestJSON(path: "/api/bindings", method: "POST", body: body)
            await loadBindings()
            await refreshSlotStateOnly()
            let remoteCommand = jsonString(response, "remote_command")
            showToast(mode == "remote" ? "已创建远程节点绑定" : "已创建本机节点绑定")
            return remoteCommand.isEmpty ? nil : remoteCommand
        } catch {
            presentError(error, fallback: "创建节点绑定失败")
            return nil
        }
    }

    func patchBinding(
        slotId: String,
        role: String? = nil,
        backend: String? = nil,
        displayName: String? = nil,
        isDefaultPlanner: Bool? = nil
    ) async {
        var body: [String: Any] = [:]
        if let role {
            body["role"] = role
        }
        if let backend {
            body["backend"] = backend
        }
        if let displayName {
            body["display_name"] = displayName
        }
        if let isDefaultPlanner {
            body["is_default_planner"] = isDefaultPlanner
        }
        guard !body.isEmpty else {
            return
        }
        do {
            _ = try await requestJSON(path: "/api/bindings/\(pathComponent(slotId))", method: "PATCH", body: body)
            await loadBindings()
            await refreshSlotStateOnly()
        } catch {
            presentError(error, fallback: "更新节点绑定失败")
        }
    }

    func deleteBinding(slotId: String) async {
        do {
            _ = try await requestJSON(path: "/api/bindings/\(pathComponent(slotId))", method: "DELETE", body: [:])
            bindings.removeAll { $0.slotId == slotId }
            slots.removeAll { $0.slotId == slotId }
            if defaultPlanner == slotId {
                defaultPlanner = ""
            }
        } catch {
            presentError(error, fallback: "删除节点绑定失败")
        }
    }

    func setSlotBackend(slotId: String, backend: String) async {
        do {
            let response = try await requestJSON(
                path: "/api/slots/\(pathComponent(slotId))/backend",
                method: "POST",
                body: ["backend": backend]
            )
            if let dictionary = response["slot"] as? [String: Any], let updated = AgentSlot(json: dictionary) {
                upsertSlot(updated, raw: dictionary)
            }
        } catch {
            presentError(error, fallback: "切换后端失败")
        }
    }

    func probeSlotHealth(slotId: String) async -> SlotHealthResult? {
        do {
            let response = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/health")
            let raw = jsonDataString(response)
            let status = jsonString(response, "status", default: "unknown")
            let summary = "\(status) · \(jsonString(response, "worker_version", default: "未提供版本"))"
            return SlotHealthResult(ok: status != "offline", summary: summary, raw: raw)
        } catch {
            presentError(error, fallback: "健康探测失败")
            return nil
        }
    }

    func syncWorker(slotId: String) async {
        do {
            _ = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/sync", method: "POST", body: [:])
            showToast("已请求同步 Worker")
        } catch {
            presentError(error, fallback: "同步 Worker 失败")
        }
    }

    // MARK: - PTY actions

    func startPty(slotId: String, backend: String, subdir: String, useWorktree: Bool) async {
        if (ptyBuffers[slotId] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            ptyBuffers[slotId] = "正在启动 \(backend) 终端...\n"
        }
        let body: [String: Any] = [
            "backend": backend,
            "subdir": subdir,
            "use_worktree": useWorktree,
            "cols": 120,
            "rows": 32
        ]
        do {
            let response = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/pty/start", method: "POST", body: body)
            if let stateDictionary = response["pty_state"] as? [String: Any], let state = PtySlotState(json: stateDictionary) {
                ptyStates[slotId] = state
            }
        } catch {
            presentError(error, fallback: "启动终端失败")
        }
    }

    func stopPty(slotId: String) async {
        do {
            _ = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/pty/stop", method: "POST", body: [:])
            if var state = ptyStates[slotId] {
                state.status = "stopped"
                ptyStates[slotId] = state
            }
        } catch {
            presentError(error, fallback: "停止终端失败")
        }
    }

    func sendPtyInput(slotId: String, data: String, appendNewline: Bool = false) async {
        do {
            _ = try await requestJSON(
                path: "/api/slots/\(pathComponent(slotId))/pty/input",
                method: "POST",
                body: ["data": data, "append_newline": appendNewline]
            )
        } catch {
            presentError(error, fallback: "发送终端输入失败")
        }
    }

    // MARK: - Local and remote actions

    func openLocalApp(_ app: String, fromDuo: Bool = false) async {
        do {
            var body: [String: Any] = ["app": app]
            if fromDuo { body["from_duo"] = true }
            _ = try await requestJSON(path: "/api/local/open-app", method: "POST", body: body)
        } catch {
            presentError(error, fallback: "打开本地应用失败")
        }
    }

    func installProtocolSkill(targets: [String] = ["all"]) async {
        do {
            let response = try await requestJSON(
                path: "/api/duo/install-protocol-skill",
                method: "POST",
                body: ["targets": targets]
            )
            let results = (response["results"] as? [[String: Any]]) ?? []
            let installed = results.filter { ($0["status"] as? String) == "installed" }.count
            let upToDate = results.filter { ($0["status"] as? String) == "up_to_date" }.count
            showToast("协议 Skill 已同步（安装 \(installed) 个，已是最新 \(upToDate) 个）")
        } catch {
            presentError(error, fallback: "同步协议 Skill 失败")
        }
    }

    func quitLocalApp(_ app: String) async {
        do {
            _ = try await requestJSON(path: "/api/local/quit-app", method: "POST", body: ["app": app])
            await refreshCliAccounts()
            showToast("已请求关闭 \(app)")
        } catch {
            presentError(error, fallback: "关闭桌面端失败")
        }
    }

    // MARK: - CLI & API Account Configuration

    func refreshCliAccounts() async {
        do {
            let json = try await requestJSON(path: "/api/cli-accounts", method: "GET")
            let rows = (json["accounts"] as? [[String: Any]]) ?? []
            cliAccounts = rows.compactMap(CliAccount.init(dict:))
        } catch {
            // Keep existing list on transient poll failure
        }
    }

    func discoverLocalAccounts() async {
        do {
            let json = try await requestJSON(path: "/api/cli-accounts/discover", method: "POST")
            let added = (json["added"] as? [[String: Any]]) ?? []
            let rows = (json["accounts"] as? [[String: Any]]) ?? []
            cliAccounts = rows.compactMap(CliAccount.init(dict:))
            if added.isEmpty {
                showToast("已全部识别，无新增本机账号")
            } else {
                showToast("已探测并新增 \(added.count) 个本机账号")
            }
        } catch {
            presentError(error, fallback: "探测本机账号失败")
        }
    }

    func createCliAccount(
        platform: String,
        label: String,
        isolated: Bool,
        sharesGuiAccount: Bool,
        guiAppName: String,
        endpointKind: String = "cli",
        accountSource: String = "official",
        relayUrl: String = ""
    ) async -> Bool {
        do {
            _ = try await requestJSON(
                path: "/api/cli-accounts",
                method: "POST",
                body: [
                    "platform": platform,
                    "label": label,
                    "isolated": isolated,
                    "shares_gui_account": sharesGuiAccount,
                    "gui_app_name": guiAppName,
                    "endpoint_kind": endpointKind,
                    "account_source": accountSource,
                    "relay_url": relayUrl,
                ]
            )
            await refreshCliAccounts()
            showToast("已添加账号「\(label)」")
            return true
        } catch {
            presentError(error, fallback: "添加 CLI 账号失败")
            return false
        }
    }

    func launchCliAccountTerminal(id: String) async {
        do {
            _ = try await requestJSON(
                path: "/api/cli-accounts/\(pathComponent(id))/launch-terminal",
                method: "POST"
            )
        } catch {
            presentError(error, fallback: "打开账号终端失败")
        }
    }

    func activateCliAccount(id: String) async {
        do {
            _ = try await requestJSON(path: "/api/cli-accounts/\(pathComponent(id))/activate", method: "POST")
            await refreshCliAccounts()
            showToast("已切换启用账号")
        } catch {
            presentError(error, fallback: "切换账号失败")
        }
    }

    func toggleCliAccountGuiMutex(id: String, sharesGuiAccount: Bool) async {
        do {
            _ = try await requestJSON(
                path: "/api/cli-accounts/\(pathComponent(id))",
                method: "PUT",
                body: ["shares_gui_account": sharesGuiAccount]
            )
            await refreshCliAccounts()
        } catch {
            presentError(error, fallback: "更新同号互斥保护失败")
        }
    }

    func deleteCliAccount(id: String) async {
        do {
            _ = try await requestJSON(path: "/api/cli-accounts/\(pathComponent(id))", method: "DELETE")
            await refreshCliAccounts()
            showToast("已删除 CLI 账号")
        } catch {
            presentError(error, fallback: "删除 CLI 账号失败")
        }
    }

    func loginCliAccount(id: String) async {
        do {
            _ = try await requestJSON(path: "/api/cli-accounts/\(pathComponent(id))/login", method: "POST")
            showToast("已在终端打开登录流程")
        } catch {
            presentError(error, fallback: "打开登录终端失败")
        }
    }

    func refreshApiProviders() async {
        do {
            let json = try await requestJSON(path: "/api/providers", method: "GET")
            let rows = (json["providers"] as? [[String: Any]]) ?? []
            apiProviders = rows.compactMap(ApiProviderItem.init(dict:))
        } catch {
            // Keep existing list on transient poll failure
        }
    }

    func probeApiProvider(baseUrl: String, apiKey: String) async -> (ok: Bool, message: String, recommendedModel: String) {
        do {
            let json = try await requestJSON(
                path: "/api/providers/probe",
                method: "POST",
                body: ["base_url": baseUrl, "api_key": apiKey]
            )
            let ok = (json["ok"] as? Bool) ?? false
            let rec = (json["recommended_model"] as? String) ?? ""
            let models = (json["models"] as? [String]) ?? []
            let err = (json["error"] as? String) ?? ""
            let msg = ok ? "连接成功（发现 \(models.count) 个模型）" : (err.isEmpty ? "测活失败" : err)
            return (ok, msg, rec)
        } catch {
            return (false, error.localizedDescription, "")
        }
    }

    func createApiProvider(name: String, baseUrl: String, apiKey: String, defaultModel: String) async -> Bool {
        do {
            _ = try await requestJSON(
                path: "/api/providers",
                method: "POST",
                body: [
                    "name": name,
                    "base_url": baseUrl,
                    "api_key": apiKey,
                    "default_model": defaultModel,
                ]
            )
            await refreshApiProviders()
            showToast("已保存 API「\(name)」")
            return true
        } catch {
            presentError(error, fallback: "保存 API 失败")
            return false
        }
    }

    func toggleApiProvider(id: String, enabled: Bool) async {
        do {
            _ = try await requestJSON(
                path: "/api/providers/\(pathComponent(id))/toggle",
                method: "POST",
                body: ["enabled": enabled]
            )
            await refreshApiProviders()
        } catch {
            presentError(error, fallback: "切换 API 状态失败")
        }
    }

    func deleteApiProvider(id: String) async {
        do {
            _ = try await requestJSON(path: "/api/providers/\(pathComponent(id))", method: "DELETE")
            await refreshApiProviders()
            showToast("已删除 API")
        } catch {
            presentError(error, fallback: "删除 API 失败")
        }
    }

    func openRustDesk(target: String, metaKey: String? = nil) async {
        do {
            _ = try await requestJSON(path: "/api/local/open-rustdesk", method: "POST", body: ["target": target])
            if let metaKey {
                lastConnectedAt[metaKey] = Date().timeIntervalSince1970
            }
        } catch {
            presentError(error, fallback: "打开 RustDesk 失败")
        }
    }

    func probeRemote(host: String, metaKey: String? = nil) async {
        guard !host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }
        let queryHost = percentEncode(host)
        do {
            let response = try await requestJSON(path: "/api/remote/probe?host=\(queryHost)&port=21118")
            guard let probe = RemoteProbeResult(json: response) else {
                throw StoreError.invalidResponse
            }
            let key = metaKey ?? host
            remoteProbes[key] = probe
        } catch {
            presentError(error, fallback: "远程探测失败")
        }
    }

    func probeAllRemote() async {
        var targets: [(String, String)] = remoteInfo.peers.map { ($0.tailscaleIp, $0.id) }
        targets.append(contentsOf: customPeers.map { ($0.target, $0.id) })
        for (host, key) in targets where !host.isEmpty {
            await probeRemote(host: host, metaKey: key)
        }
    }

    func addCustomPeer(name: String, target: String) {
        let peer = CustomRemotePeer(name: name, target: target)
        customPeers.append(peer)
        persistCustomPeers()
    }

    func removeCustomPeer(id: String) {
        customPeers.removeAll { $0.id == id }
        persistCustomPeers()
    }

    func setBackupRustDeskID(_ value: String, for key: String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            backupRustDeskIDs.removeValue(forKey: key)
        } else {
            backupRustDeskIDs[key] = trimmed
        }
        UserDefaults.standard.set(backupRustDeskIDs, forKey: Self.backupRustDeskIDsKey)
    }

    // MARK: - Duo actions

    func sendDuoToSource(_ content: String) async {
        let trimmed = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return
        }

        if duoSourceId.isEmpty, let selectedChat {
            await sendChatMessage(chatId: selectedChat.id, content: trimmed, subdir: selectedWorkspace)
            return
        }

        let sourceBackend = slot(for: duoSourceId)?.backend.lowercased() ?? ""
        let matchingChat = [selectedChat]
            .compactMap { $0 }
            .filter { chat in
                guard !sourceBackend.isEmpty else {
                    return false
                }
                return sourceBackend.contains(chat.brain.lowercased()) || chat.brain.lowercased().contains(sourceBackend)
            }
            .first
            ?? chats.first { chat in
                guard !sourceBackend.isEmpty else {
                    return false
                }
                return sourceBackend.contains(chat.brain.lowercased()) || chat.brain.lowercased().contains(sourceBackend)
            }

        if let matchingChat {
            await sendChatMessage(chatId: matchingChat.id, content: trimmed, subdir: selectedWorkspace)
            return
        }

        guard !duoSourceId.isEmpty else {
            showToast("请先选择源端聊天", isError: true)
            return
        }

        do {
            _ = try await requestJSON(
                path: "/api/slots/\(pathComponent(duoSourceId))/ask",
                method: "POST",
                body: ["prompt": trimmed, "subdir": selectedWorkspace]
            )
            let event = DuoEvent(
                source: duoSourceId,
                kind: "source",
                text: "已发送给源端：\(trimmed)"
            )
            duoEvents.append(event)
            duoEvents = Array(duoEvents.suffix(200))
            showToast("已发送给源端")
        } catch {
            duoEvents.append(
                DuoEvent(
                    source: duoSourceId,
                    kind: "source",
                    text: "发送给源端失败",
                    isError: true
                )
            )
            duoEvents = Array(duoEvents.suffix(200))
            presentError(error, fallback: "发送给源端失败")
        }
    }

    func dispatchDuoTargets(_ content: String) async {
        let targetIDs = duoTargetIds
        guard !targetIDs.isEmpty else {
            showToast("请先添加至少一个执行端", isError: true)
            return
        }
        let prompt = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else {
            return
        }
        let subdir = selectedWorkspace
        var successCount = 0
        await withTaskGroup(of: Bool.self) { group in
            for slotID in targetIDs {
                group.addTask { [weak self] in
                    guard let self else {
                        return false
                    }
                    do {
                        _ = try await self.requestJSON(
                            path: "/api/slots/\(self.pathComponent(slotID))/ask",
                            method: "POST",
                            body: ["prompt": prompt, "subdir": subdir]
                        )
                        return true
                    } catch {
                        return false
                    }
                }
            }
            for await success in group where success {
                successCount += 1
            }
        }
        let failedCount = targetIDs.count - successCount
        let message = "已协同派发 \(targetIDs.count) 台（成功 \(successCount) / 失败 \(failedCount)）"
        duoEvents.append(DuoEvent(source: duoSourceId, kind: "dispatch", text: message, isError: failedCount > 0))
        duoEvents = Array(duoEvents.suffix(200))
        showToast(message, isError: failedCount > 0)
    }

    func addDuoTarget(_ slotId: String) {
        guard !duoTargetIds.contains(slotId) else {
            return
        }
        duoTargetIds.append(slotId)
    }

    func addAllOnlineDuoTargets() {
        for slot in onlineSlots where slot.slotId != duoSourceId {
            addDuoTarget(slot.slotId)
        }
    }

    func removeDuoTarget(_ slotId: String) {
        duoTargetIds.removeAll { $0 == slotId }
    }

    // MARK: - UI helpers

    func showToast(_ message: String, isError: Bool = false) {
        let safeMessage = redacted(message)
        let token = UUID()
        toastToken = token
        toastMessage = safeMessage
        toastIsError = isError
        Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: 3_200_000_000)
            } catch {
                return
            }
            guard let self, self.toastToken == token else {
                return
            }
            self.toastMessage = nil
        }
    }

    func openRepoInFinder() {
        NSWorkspace.shared.open(expandedRepoPath)
    }

    // MARK: - HTTP helpers

    private func healthIsAvailable() async -> Bool {
        do {
            _ = try await requestJSON(path: "/health")
            return true
        } catch {
            return false
        }
    }

    private func refreshSlotStateOnly() async {
        do {
            let snapshot = try await requestJSON(path: "/api/state")
            applySnapshot(snapshot)
        } catch {
            presentError(error, fallback: "刷新节点状态失败")
        }
    }

    private func decodeJSONDictionary(_ data: Data) async -> JSONDictBox? {
        await Task.detached(priority: .userInitiated) { () -> JSONDictBox? in
            guard let object = try? JSONSerialization.jsonObject(with: data),
                  let dictionary = object as? [String: Any] else {
                return nil
            }
            return JSONDictBox(dictionary)
        }.value
    }

    private func requestJSON(
        path: String,
        method: String = "GET",
        body: [String: Any]? = nil
    ) async throws -> [String: Any] {
        var request = try makeRequest(path: path, method: method, body: body)
        request.timeoutInterval = 30
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await URLSession.shared.data(for: request)
        } catch {
            throw StoreError.message("无法连接到本地后端")
        }
        guard let httpResponse = response as? HTTPURLResponse else {
            throw StoreError.invalidResponse
        }
        guard (200..<300).contains(httpResponse.statusCode) else {
            throw httpError(status: httpResponse.statusCode, data: data)
        }
        if data.isEmpty {
            return [:]
        }
        guard let box = await decodeJSONDictionary(data) else {
            throw StoreError.invalidResponse
        }
        return box.value
    }

    private func makeRequest(path: String, method: String, body: [String: Any]?) throws -> URLRequest {
        guard let url = URL(string: serverURLString + path) else {
            throw StoreError.invalidURL
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("Bearer \(hubToken)", forHTTPHeaderField: "Authorization")
        request.setValue(hubToken, forHTTPHeaderField: "X-Hub-Token")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body {
            guard JSONSerialization.isValidJSONObject(body) else {
                throw StoreError.message("请求内容无效")
            }
            request.httpBody = try JSONSerialization.data(withJSONObject: body, options: [])
        }
        return request
    }

    private func httpError(status: Int, data: Data) -> StoreError {
        var message = ""
        if let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let detail = object["detail"] as? [String: Any] {
                let code = jsonString(detail, "error_code", "code")
                let detailMessage = jsonString(detail, "message", "error", "detail")
                message = [code, detailMessage].filter { !$0.isEmpty }.joined(separator: ": ")
            } else {
                message = jsonString(object, "detail", "error", "message")
            }
        } else if let text = String(data: data, encoding: .utf8) {
            message = text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        message = redacted(message)
        return .http(status: status, message: message)
    }

    private func pathComponent(_ value: String) -> String {
        percentEncode(value, allowed: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/")))
    }

    private func percentEncode(_ value: String, allowed: CharacterSet = .urlQueryAllowed) -> String {
        value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }

    private func jsonDataString(_ value: [String: Any]) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys, .prettyPrinted]) else {
            return "{}"
        }
        return String(data: data, encoding: .utf8) ?? "{}"
    }

    private func redacted(_ text: String) -> String {
        guard !hubToken.isEmpty else {
            return text
        }
        return text.replacingOccurrences(of: hubToken, with: "[REDACTED]")
    }

    private func presentError(_ error: Error, fallback: String) {
        let message = redacted(error.localizedDescription)
        lastError = message.isEmpty ? fallback : message
        showToast(lastError, isError: true)
    }

    // MARK: - Persistence helpers

    private static func decodeCustomPeers() -> [CustomRemotePeer] {
        guard let data = UserDefaults.standard.data(forKey: Self.customPeersKey),
              let peers = try? JSONDecoder().decode([CustomRemotePeer].self, from: data) else {
            return []
        }
        return peers
    }

    private func persistCustomPeers() {
        guard let data = try? JSONEncoder().encode(customPeers) else {
            return
        }
        UserDefaults.standard.set(data, forKey: Self.customPeersKey)
    }

    private func sortedOnlineFirst(_ values: [AgentSlot]) -> [AgentSlot] {
        values.sorted { left, right in
            if left.isOnline != right.isOnline {
                return left.isOnline && !right.isOnline
            }
            return left.label.localizedCaseInsensitiveCompare(right.label) == .orderedAscending
        }
    }
}
