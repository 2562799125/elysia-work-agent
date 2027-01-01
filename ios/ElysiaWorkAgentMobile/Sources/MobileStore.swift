import Foundation
import SwiftUI
import UIKit

private final class JSONDictBox: @unchecked Sendable {
    let value: [String: Any]

    init(_ value: [String: Any]) {
        self.value = value
    }
}

@MainActor final class MobileStore: ObservableObject {
    // MARK: - Published connection and navigation state

    @Published var connectionState: ConnectionState
    @Published var selectedTab: MobileTab = .cliDirect
    @Published var cliSubMode: MobileCliSubMode = .chat
    @Published var slots: [AgentSlot] = []
    @Published var bindings: [NodeBinding] = []
    @Published var defaultPlanner: String = ""
    @Published var workspaces: [LocalWorkspace] = []
    @Published var chats: [MasterChat] = []
    @Published var selectedChatId: String?
    @Published var selectedChat: MasterChat?
    @Published var thinkingChatIds: Set<String> = []
    @Published var pipelines: [PipelineItem] = []
    @Published var approvals: [ApprovalItem] = []
    @Published var diffText: String = ""
    @Published var diffLines: [DiffLine] = []
    @Published var diffSlotId: String?
    @Published var remoteInfo = RemoteInfo()
    @Published var remoteProbes: [String: RemoteProbeResult] = [:]
    @Published var customPeers: [CustomRemotePeer] {
        didSet {
            persistCustomPeers()
        }
    }
    @Published var backupRustDeskIDs: [String: String] {
        didSet {
            UserDefaults.standard.set(backupRustDeskIDs, forKey: Self.backupRustDeskIDsKey)
        }
    }
    @Published var duoSourceId: String = ""
    @Published var duoTargetIds: [String] {
        didSet {
            UserDefaults.standard.set(duoTargetIds, forKey: Self.duoTargetIdsKey)
        }
    }
    @Published var duoEvents: [DuoEvent] = []
    @Published var selectedSlotId: String = ""
    @Published var selectedWorkspace: String = ""
    @Published var ptyBuffers: [String: String] = [:]
    @Published var ptyStates: [String: PtySlotState] = [:]
    @Published var toastMessage: String?
    @Published var toastIsError: Bool = false
    @Published var showPairingSheet: Bool = false
    @Published var showChatListSheet: Bool = false

    @Published private(set) var hasHubToken: Bool

    // MARK: - Persisted configuration

    @Published var serverURL: String {
        didSet {
            let normalized = Self.normalizeServerURL(serverURL)
            if serverURL != normalized {
                serverURL = normalized
                return
            }
            UserDefaults.standard.set(normalized, forKey: Self.serverURLKey)
            if normalized.isEmpty || hubToken.isEmpty {
                connectionState = .unconfigured
            }
        }
    }

    // MARK: - Private state

    private static let serverURLKey = "elysiaWorkAgentMobile.serverURL"
    private static let customPeersKey = "elysiaWorkAgentMobile.customPeers"
    private static let backupRustDeskIDsKey = "elysiaWorkAgentMobile.backupRustDeskIDs"
    private static let duoTargetIdsKey = "elysiaWorkAgentMobile.duoTargetIds"

    private var hubToken: String
    private var webSocketTask: URLSessionWebSocketTask?
    private var receiveTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var chatCache: [String: MasterChat] = [:]
    private var chatLoadGeneration = 0
    private var toastToken = UUID()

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
                return message.isEmpty ? "请求失败（\(status)）" : message
            case let .message(message):
                return message
            }
        }
    }

    // MARK: - Initialization

    init() {
        let storedURL = UserDefaults.standard.string(forKey: Self.serverURLKey) ?? ""
        let normalizedURL = Self.normalizeServerURL(storedURL)
        let loadedToken = KeychainHelper.loadToken()
        self.connectionState = normalizedURL.isEmpty || loadedToken.isEmpty ? .unconfigured : .disconnected
        self.customPeers = Self.decodeCustomPeers()
        self.backupRustDeskIDs = UserDefaults.standard.dictionary(forKey: Self.backupRustDeskIDsKey) as? [String: String] ?? [:]
        self.duoTargetIds = UserDefaults.standard.stringArray(forKey: Self.duoTargetIdsKey) ?? []
        self.hasHubToken = !loadedToken.isEmpty
        self.serverURL = normalizedURL
        self.hubToken = loadedToken
    }

    // MARK: - Pairing and lifecycle

    func savePairing(url: String, token: String) {
        let normalizedURL = Self.normalizeServerURL(url)
        let normalizedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedURL.isEmpty else {
            showToast("请输入有效的服务地址", isError: true)
            return
        }
        serverURL = normalizedURL
        hubToken = normalizedToken
        KeychainHelper.saveToken(normalizedToken)
        hasHubToken = !normalizedToken.isEmpty
        connectionState = hasHubToken ? .disconnected : .unconfigured
        showToast("配对信息已保存")
    }

    func clearPairing() {
        disconnect()
        serverURL = ""
        hubToken = ""
        KeychainHelper.deleteToken()
        hasHubToken = false
        connectionState = .unconfigured
        showToast("已清除配对信息")
    }

    func applyScannedPairing(_ raw: String) -> Bool {
        guard let payload = PairingPayload(raw: raw), !payload.url.isEmpty else {
            showToast("二维码内容无效", isError: true)
            return false
        }
        savePairing(url: payload.url, token: payload.token)
        return true
    }

    func bootstrap() async {
        guard !serverURL.isEmpty, !hubToken.isEmpty else {
            connectionState = .unconfigured
            return
        }
        connectionState = .connecting
        do {
            _ = try await requestJSON(path: "/health")
            connectionState = .connected
            await refreshAll()
            connectWebSocket()
        } catch {
            connectionState = .disconnected
            presentError(error, fallback: "无法连接到工作台")
            scheduleReconnect()
        }
    }

    func foregroundReconnect() {
        guard !serverURL.isEmpty, !hubToken.isEmpty else {
            connectionState = .unconfigured
            return
        }
        if webSocketTask == nil {
            Task { [weak self] in
                await self?.bootstrap()
            }
        }
    }

    func disconnect() {
        reconnectTask?.cancel()
        reconnectTask = nil
        receiveTask?.cancel()
        receiveTask = nil
        webSocketTask?.cancel(with: .goingAway, reason: nil)
        webSocketTask = nil
        if serverURL.isEmpty || hubToken.isEmpty {
            connectionState = .unconfigured
        } else {
            connectionState = .disconnected
        }
    }

    func scenePhaseChanged(_ phase: ScenePhase) {
        switch phase {
        case .active:
            foregroundReconnect()
        case .background:
            disconnect()
        default:
            break
        }
    }

    // MARK: - REST loading

    func refreshAll() async {
        async let stateTask = refreshState()
        async let bindingsTask = loadBindings()
        async let workspacesTask = loadWorkspaces()
        async let chatsTask = loadChats()
        async let approvalsTask = loadApprovals()
        async let remoteInfoTask = loadRemoteInfo()

        await stateTask
        await bindingsTask
        await workspacesTask
        await chatsTask
        await approvalsTask
        await remoteInfoTask
    }

    private func refreshState() async {
        do {
            let response = try await requestJSON(path: "/api/state")
            applySnapshot(response)
        } catch {
            presentError(error, fallback: "刷新状态失败")
        }
    }

    func loadBindings() async {
        do {
            let response = try await requestJSON(path: "/api/bindings")
            bindings = jsonArray(response, "bindings").compactMap { item in
                (item as? [String: Any]).flatMap(NodeBinding.init(json:))
            }
            defaultPlanner = jsonString(response, "default_planner")
        } catch {
            presentError(error, fallback: "加载节点绑定失败")
        }
    }

    func loadWorkspaces() async {
        do {
            let response = try await requestJSON(path: "/api/workspaces")
            workspaces = jsonArray(response, "workspaces").compactMap { item in
                (item as? [String: Any]).flatMap(LocalWorkspace.init(json:))
            }
        } catch {
            presentError(error, fallback: "加载工作区失败")
        }
    }

    private func loadChats() async {
        do {
            let response = try await requestJSON(path: "/api/chats")
            let loaded = jsonArray(response, "chats").compactMap { item in
                (item as? [String: Any]).flatMap(MasterChat.init(json:))
            }
            chats = loaded.map { chat in
                if let cached = chatCache[chat.id], chat.messages.isEmpty, !cached.messages.isEmpty {
                    var merged = chat
                    merged.messages = cached.messages
                    merged.messageCount = max(merged.messageCount, cached.messageCount)
                    chatCache[chat.id] = merged
                    return merged
                }
                chatCache[chat.id] = chat
                return chat
            }
            if let selectedChatId, chats.contains(where: { $0.id == selectedChatId }) {
                await loadChat(selectedChatId)
            } else if let first = chats.first {
                selectChat(first)
            } else {
                selectedChatId = nil
                selectedChat = nil
            }
        } catch {
            presentError(error, fallback: "加载对话列表失败")
        }
    }

    func loadApprovals() async {
        do {
            let response = try await requestJSON(path: "/api/approvals")
            approvals = jsonArray(response, "approvals").compactMap { item in
                (item as? [String: Any]).flatMap(ApprovalItem.init(json:))
            }
        } catch {
            presentError(error, fallback: "加载审批列表失败")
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

    func selectChat(_ chat: MasterChat) {
        selectedChatId = chat.id
        selectedChat = chatCache[chat.id] ?? chat
        chatCache[chat.id] = selectedChat
        if !chat.workspacePath.isEmpty {
            selectedWorkspace = chat.workspacePath
        }
        chatLoadGeneration += 1
        let generation = chatLoadGeneration
        let chatId = chat.id
        Task { [weak self] in
            await self?.loadChat(chatId, generation: generation)
        }
    }

    private func loadChat(_ chatId: String, generation: Int? = nil) async {
        do {
            let response = try await requestJSON(path: "/api/chats/\(pathComponent(chatId))")
            guard let dictionary = response["chat"] as? [String: Any], let chat = MasterChat(json: dictionary) else {
                throw StoreError.invalidResponse
            }
            chatCache[chat.id] = chat
            upsertChat(chat)
            if selectedChatId == chatId && (generation == nil || generation == chatLoadGeneration) {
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
            selectedChatId = chat.id
            selectedChat = chat
            return chat
        } catch {
            presentError(error, fallback: "创建聊天失败")
            return nil
        }
    }

    func deleteChat(_ chat: MasterChat) async {
        do {
            _ = try await requestJSON(path: "/api/chats/\(pathComponent(chat.id))", method: "DELETE", body: [:])
            chatCache.removeValue(forKey: chat.id)
            chatLoadGeneration += 1
            chats.removeAll { $0.id == chat.id }
            if selectedChatId == chat.id {
                selectedChatId = chats.first?.id
                selectedChat = nil
                if let next = chats.first {
                    selectChat(next)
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
            selectedWorkspace = path
            if let dictionary = response["chat"] as? [String: Any], let updated = MasterChat(json: dictionary) {
                chatCache[updated.id] = updated
                upsertChat(updated)
                if selectedChatId == updated.id {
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
                if selectedChatId == updated.id {
                    selectedChat = updated
                }
                if mode == .turbo {
                    notifyHaptic(.warning)
                } else {
                    haptic(.light)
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
            if jsonString(response, "status") == "waiting_bridge" {
                let reply = jsonString(response, "reply")
                if !reply.isEmpty {
                    appendMessageIfNeeded(ChatMessage(chatId: chatId, role: "system", content: reply, brain: selectedChat?.brain ?? "antigravity"))
                }
                thinkingChatIds.remove(chatId)
            }
        } catch {
            thinkingChatIds.remove(chatId)
            presentError(error, fallback: "发送消息失败")
        }
    }

    // MARK: - Review, diff, PTY and duo actions

    func resolveApproval(subtaskId: String, decision: String, feedback: String = "") async {
        do {
            let response = try await requestJSON(
                path: "/api/approvals/\(pathComponent(subtaskId))",
                method: "POST",
                body: ["decision": decision, "feedback": feedback]
            )
            approvals = jsonArray(response, "approvals").compactMap { item in
                (item as? [String: Any]).flatMap(ApprovalItem.init(json:))
            }
            notifyHaptic(.success)
        } catch {
            presentError(error, fallback: "审批操作失败")
        }
    }

    func loadDiff(slotId: String) async {
        do {
            let response = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/pty/diff")
            let text = jsonString(response, "diff", "text", "output")
            diffSlotId = slotId
            diffText = text
            diffLines = parseUnifiedDiff(text)
        } catch {
            presentError(error, fallback: "加载差异失败")
        }
    }

    func loadSlotHealth(slotId: String) async -> SlotHealthResult? {
        do {
            let response = try await requestJSON(path: "/api/slots/\(pathComponent(slotId))/health")
            let status = jsonString(response, "status", default: "unknown")
            let version = jsonString(response, "worker_version", default: "未提供版本")
            let summary = "\(status) · \(version)"
            return SlotHealthResult(ok: status != "offline", summary: summary, raw: jsonDataString(response))
        } catch {
            presentError(error, fallback: "健康探测失败")
            return nil
        }
    }

    func startPty(slotId: String, backend: String, subdir: String, useWorktree: Bool) async {
        do {
            let response = try await requestJSON(
                path: "/api/slots/\(pathComponent(slotId))/pty/start",
                method: "POST",
                body: ["backend": backend, "subdir": subdir, "use_worktree": useWorktree, "cols": 80, "rows": 28]
            )
            if let dictionary = response["pty_state"] as? [String: Any], let state = PtySlotState(json: dictionary) {
                ptyStates[slotId] = state
            }
            ptyBuffers[slotId] = ""
            haptic()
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

    func sendDuoToSource(_ content: String) async {
        let prompt = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else {
            return
        }
        if duoSourceId.isEmpty, let selectedChat {
            await sendChatMessage(chatId: selectedChat.id, content: prompt, subdir: selectedWorkspace)
            return
        }
        guard !duoSourceId.isEmpty else {
            showToast("请先选择源端", isError: true)
            return
        }
        do {
            _ = try await requestJSON(
                path: "/api/slots/\(pathComponent(duoSourceId))/ask",
                method: "POST",
                body: ["prompt": prompt, "subdir": selectedWorkspace]
            )
            appendDuoEvent(DuoEvent(source: duoSourceId, kind: "source", text: "已发送给源端"))
            showToast("已发送给源端")
        } catch {
            appendDuoEvent(DuoEvent(source: duoSourceId, kind: "source", text: "发送给源端失败", isError: true))
            presentError(error, fallback: "发送给源端失败")
        }
    }

    func dispatchDuoTargets(_ content: String) async {
        let prompt = content.trimmingCharacters(in: .whitespacesAndNewlines)
        let targets = duoTargetIds
        guard !prompt.isEmpty else {
            return
        }
        guard !targets.isEmpty else {
            showToast("请先添加至少一个执行端", isError: true)
            return
        }
        var successCount = 0
        for slotId in targets {
            do {
                _ = try await requestJSON(
                    path: "/api/slots/\(pathComponent(slotId))/ask",
                    method: "POST",
                    body: ["prompt": prompt, "subdir": selectedWorkspace]
                )
                successCount += 1
            } catch {
                continue
            }
        }
        let message = "已协同派发 \(targets.count) 台（成功 \(successCount) / 失败 \(targets.count - successCount)）"
        appendDuoEvent(DuoEvent(source: duoSourceId, kind: "dispatch", text: message, isError: successCount != targets.count))
        showToast(message, isError: successCount != targets.count)
    }

    // MARK: - Remote actions and persisted peers

    func probeRemote(host: String) async {
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return
        }
        do {
            let encoded = percentEncode(trimmed)
            let response = try await requestJSON(path: "/api/remote/probe?host=\(encoded)&port=21118")
            guard let probe = RemoteProbeResult(json: response) else {
                throw StoreError.invalidResponse
            }
            remoteProbes[trimmed] = probe
        } catch {
            presentError(error, fallback: "远程探测失败")
        }
    }

    func probeAllRemote() async {
        let peerTargets = remoteInfo.peers.map(\.tailscaleIp) + customPeers.map(\.target)
        for target in peerTargets where !target.isEmpty {
            await probeRemote(host: target)
        }
    }

    func addCustomPeer(name: String, target: String) {
        let cleanName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanTarget = target.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanName.isEmpty, !cleanTarget.isEmpty else {
            return
        }
        customPeers.append(CustomRemotePeer(name: cleanName, target: cleanTarget))
        persistCustomPeers()
    }

    func removeCustomPeer(id: String) {
        customPeers.removeAll { $0.id == id }
        persistCustomPeers()
    }

    func setBackupRustDeskID(_ value: String, for key: String) {
        let cleanValue = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleanValue.isEmpty {
            backupRustDeskIDs.removeValue(forKey: key)
        } else if isValidRustDeskID(cleanValue) {
            backupRustDeskIDs[key] = cleanValue
        } else {
            showToast("RustDesk ID 应为 6–15 位数字", isError: true)
            return
        }
        UserDefaults.standard.set(backupRustDeskIDs, forKey: Self.backupRustDeskIDsKey)
    }

    func openRustDesk(target: String) {
        let cleanTarget = target.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTarget.isEmpty else {
            showToast("RustDesk 目标为空", isError: true)
            return
        }
        let encoded = cleanTarget.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? cleanTarget
        guard let url = URL(string: "rustdesk://connection/new/\(encoded)") else {
            showToast("RustDesk 地址无效", isError: true)
            return
        }
        UIApplication.shared.open(url)
    }

    // MARK: - Haptics and UI feedback

    func haptic(_ style: UIImpactFeedbackGenerator.FeedbackStyle = .light) {
        let generator = UIImpactFeedbackGenerator(style: style)
        generator.prepare()
        generator.impactOccurred()
    }

    func notifyHaptic(_ type: UINotificationFeedbackGenerator.FeedbackType) {
        let generator = UINotificationFeedbackGenerator()
        generator.prepare()
        generator.notificationOccurred(type)
    }

    func showToast(_ message: String, isError: Bool = false) {
        let safeMessage = redact(message)
        let token = UUID()
        toastToken = token
        toastMessage = safeMessage
        toastIsError = isError
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_200_000_000)
            guard let self, self.toastToken == token else {
                return
            }
            self.toastMessage = nil
        }
    }

    // MARK: - WebSocket

    private func connectWebSocket() {
        guard let base = URL(string: serverURL), !hubToken.isEmpty else {
            connectionState = .unconfigured
            return
        }
        var components = URLComponents(url: base, resolvingAgainstBaseURL: false)
        components?.scheme = base.scheme?.lowercased() == "https" ? "wss" : "ws"
        components?.path = "/ws/dashboard"
        components?.queryItems = [URLQueryItem(name: "token", value: hubToken)]
        guard let url = components?.url else {
            connectionState = .disconnected
            return
        }
        receiveTask?.cancel()
        webSocketTask?.cancel(with: .goingAway, reason: nil)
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

    private func scheduleReconnect() {
        guard reconnectTask == nil, !serverURL.isEmpty, !hubToken.isEmpty else {
            return
        }
        reconnectTask = Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: 3_000_000_000)
            } catch {
                return
            }
            guard !Task.isCancelled else {
                return
            }
            guard let self else {
                return
            }
            self.reconnectTask = nil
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
            if let incoming = AgentSlot(json: payload) {
                upsertSlot(incoming, raw: payload)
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
        case "approval_required":
            let payload = jsonDict(event, "approval", default: event)
            if let approval = ApprovalItem(json: payload) {
                approvals.removeAll { $0.subtaskId == approval.subtaskId }
                approvals.append(approval)
                notifyHaptic(.warning)
            }
        case "approval_resolved":
            let payload = jsonDict(event, "approval", default: event)
            if let approval = ApprovalItem(json: payload) {
                approvals.removeAll { $0.subtaskId == approval.subtaskId }
            }
        case "pty_output":
            handlePtyOutput(event)
        case "pty_state":
            handlePtyState(event)
        default:
            break
        }
    }

    // MARK: - Event reducers

    private func applySnapshot(_ event: [String: Any]) {
        slots = jsonArray(event, "slots").compactMap { item in
            (item as? [String: Any]).flatMap(AgentSlot.init(json:))
        }
        pipelines = jsonArray(event, "pipelines").compactMap { item in
            (item as? [String: Any]).flatMap(PipelineItem.init(json:))
        }
        approvals = jsonArray(event, "approvals").compactMap { item in
            (item as? [String: Any]).flatMap(ApprovalItem.init(json:))
        }
        if selectedSlotId.isEmpty {
            selectedSlotId = slots.first?.slotId ?? ""
        }
    }

    private func upsertSlot(_ incoming: AgentSlot, raw: [String: Any]) {
        guard let index = slots.firstIndex(where: { $0.slotId == incoming.slotId }) else {
            slots.append(incoming)
            return
        }
        var merged = incoming
        let old = slots[index]
        if raw["display_name"] == nil && raw["name"] == nil {
            merged.displayName = old.displayName
        }
        if raw["role"] == nil && raw["pinned_role"] == nil {
            merged.role = old.role
        }
        if raw["status"] == nil && raw["state"] == nil {
            merged.status = old.status
        }
        if raw["workspace"] == nil {
            merged.workspace = old.workspace
        }
        if raw["logs"] == nil && raw["recent_logs"] == nil {
            merged.logs = old.logs
        }
        slots[index] = merged
    }

    private func upsertChat(_ incoming: MasterChat) {
        var merged = incoming
        if let cached = chatCache[incoming.id], merged.messages.isEmpty, !cached.messages.isEmpty {
            merged.messages = cached.messages
            merged.messageCount = max(merged.messageCount, cached.messageCount)
        }
        chatCache[merged.id] = merged
        if let index = chats.firstIndex(where: { $0.id == merged.id }) {
            chats[index] = merged
        } else {
            chats.insert(merged, at: 0)
        }
        if selectedChatId == merged.id {
            selectedChat = merged
        }
    }

    private func appendMessageIfNeeded(_ message: ChatMessage) {
        var chat = chatCache[message.chatId] ?? chats.first(where: { $0.id == message.chatId })
        guard var current = chat else {
            return
        }
        guard !current.messages.contains(where: { $0.id == message.id }) else {
            return
        }
        current.messages.append(message)
        current.messageCount = max(current.messageCount, current.messages.count)
        current.updatedAt = Date().timeIntervalSince1970
        chatCache[current.id] = current
        upsertChat(current)
        chat = current
        if selectedChatId == current.id {
            selectedChat = current
        }
    }

    private func upsertPipeline(_ incoming: PipelineItem) {
        if let index = pipelines.firstIndex(where: { $0.id == incoming.id }) {
            pipelines[index] = incoming
        } else {
            pipelines.insert(incoming, at: 0)
        }
    }

    private func handleMasterChatMessage(_ event: [String: Any]) {
        let payload = jsonDict(event, "message", default: event)
        guard let message = ChatMessage(json: payload) else {
            return
        }
        appendMessageIfNeeded(message)
        if message.role.lowercased() == "assistant" || message.role.lowercased() == "system" {
            thinkingChatIds.remove(message.chatId)
        }
    }

    private func handleLogEvent(_ event: [String: Any]) {
        let slotId = jsonString(event, "slot_id")
        let line = stripAnsi(jsonString(event, "line", "text", "message", "data"))
        guard !slotId.isEmpty, !line.isEmpty else {
            return
        }
        if let index = slots.firstIndex(where: { $0.slotId == slotId }) {
            slots[index].logs = Array((slots[index].logs + [line]).suffix(80))
        }
        if slotId == duoSourceId || duoTargetIds.contains(slotId) {
            appendDuoEvent(DuoEvent(source: slotId, kind: "log", text: line))
        }
    }

    private func handlePtyOutput(_ event: [String: Any]) {
        let slotId = jsonString(event, "slot_id")
        let text = stripAnsi(jsonString(event, "text", "data"))
        guard !slotId.isEmpty, !text.isEmpty else {
            return
        }
        ptyBuffers[slotId] = String((ptyBuffers[slotId, default: ""] + text).suffix(60_000))
    }

    private func handlePtyState(_ event: [String: Any]) {
        let payload = jsonDict(event, "pty_state", "state", default: event)
        guard let state = PtySlotState(json: payload) else {
            return
        }
        ptyStates[state.slotId] = state
        if let index = slots.firstIndex(where: { $0.slotId == state.slotId }) {
            slots[index].ptyActiveCount = state.activeCount
        }
    }

    private func appendDuoEvent(_ event: DuoEvent) {
        duoEvents = Array((duoEvents + [event]).suffix(200))
    }

    // MARK: - JSON and HTTP helpers

    private func decodeJSONDictionary(_ data: Data) async -> JSONDictBox? {
        await Task.detached(priority: .userInitiated) {
            guard let object = try? JSONSerialization.jsonObject(with: data),
                  let dictionary = object as? [String: Any] else {
                return nil
            }
            return JSONDictBox(dictionary)
        }.value
    }

    private func requestJSON(path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> [String: Any] {
        var request = try makeRequest(path: path, method: method, body: body)
        request.timeoutInterval = 30
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await URLSession.shared.data(for: request)
        } catch {
            throw StoreError.message("无法连接到工作台")
        }
        guard let httpResponse = response as? HTTPURLResponse else {
            throw StoreError.invalidResponse
        }
        guard (200..<300).contains(httpResponse.statusCode) else {
            throw await httpError(status: httpResponse.statusCode, data: data)
        }
        guard !data.isEmpty else {
            return [:]
        }
        guard let box = await decodeJSONDictionary(data) else {
            throw StoreError.invalidResponse
        }
        return box.value
    }

    private func makeRequest(path: String, method: String, body: [String: Any]?) throws -> URLRequest {
        guard !serverURL.isEmpty, let url = URL(string: serverURL + path) else {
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

    private func httpError(status: Int, data: Data) async -> StoreError {
        let message = await Task.detached(priority: .userInitiated) {
            if let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                return jsonString(object, "detail", "error", "message")
            }
            return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        }.value
        return .http(status: status, message: redact(message))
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

    private func redact(_ text: String) -> String {
        guard !hubToken.isEmpty else {
            return text
        }
        return text.replacingOccurrences(of: hubToken, with: "[REDACTED]")
    }

    private func presentError(_ error: Error, fallback: String) {
        let message = redact(error.localizedDescription)
        showToast(message.isEmpty ? fallback : message, isError: true)
    }

    private static func normalizeServerURL(_ value: String) -> String {
        var normalized = value.trimmingCharacters(in: .whitespacesAndNewlines)
        while normalized.hasSuffix("/") {
            normalized.removeLast()
        }
        return normalized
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
}
