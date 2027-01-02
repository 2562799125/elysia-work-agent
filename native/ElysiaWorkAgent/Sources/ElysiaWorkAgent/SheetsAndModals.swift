import SwiftUI
import AppKit
import CoreImage.CIFilterBuiltins

// MARK: - Slot detail sheet

struct SlotDetailSheet: View {
    @ObservedObject var store: WorkbenchStore
    let slot: AgentSlot
    @Environment(\.dismiss) private var dismiss
    @State private var lockedRole: String
    @State private var lockedBackend: String
    @State private var healthResult: SlotHealthResult?
    @State private var showDeleteAlert = false

    init(store: WorkbenchStore, slot: AgentSlot) {
        self.store = store
        self.slot = slot
        _lockedRole = State(initialValue: slot.role)
        _lockedBackend = State(initialValue: slot.manualBackend ? slot.backend : "")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            sheetHeader
            infoGrid
            lockControls
            actionSection
            logsSection
            HStack {
                Spacer()
                Button("关闭") {
                    dismiss()
                }
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(22)
        .frame(width: 620, height: 680)
        .background(StarryTheme.bg)
        .alert("删除自定义节点？", isPresented: $showDeleteAlert) {
            Button("删除", role: .destructive) {
                Task {
                    await store.deleteBinding(slotId: slot.slotId)
                    dismiss()
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("节点绑定和本地列表记录会被移除。")
        }
    }

    private var sheetHeader: some View {
        HStack(spacing: 10) {
            Circle()
                .fill(sheetSlotColor)
                .frame(width: 10, height: 10)
            VStack(alignment: .leading, spacing: 3) {
                Text(slot.label)
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Text(slot.slotId)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(StarryTheme.textMuted)
            }
            Spacer()
            Text(slot.isOnline ? slot.statusChinese : "待接入")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(sheetSlotColor)
                .padding(.horizontal, 8)
                .padding(.vertical, 5)
                .background(sheetSlotColor.opacity(0.12))
                .clipShape(Capsule())
        }
    }

    private var infoGrid: some View {
        LazyVGrid(columns: [GridItem(.flexible(minimum: 120)), GridItem(.flexible(minimum: 120))], alignment: .leading, spacing: 10) {
            detailValue("ID", slot.slotId)
            detailValue("Host", slot.hostName.isEmpty ? "未提供" : slot.hostName)
            HStack(spacing: 5) {
                detailValue("Tailscale IP", slot.tailscaleIp.isEmpty ? "未提供" : slot.tailscaleIp)
                if !slot.tailscaleIp.isEmpty {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(slot.tailscaleIp, forType: .string)
                        store.showToast("已复制 Tailscale IP")
                    } label: {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 10))
                    }
                    .buttonStyle(.plain)
                }
            }
            detailValue("Role", slot.role)
            detailValue("Workspace", slot.workspace.isEmpty ? "未绑定" : workspaceLabel(slot.workspace))
            detailValue("Backend", slot.backend.isEmpty ? "自动推荐" : slot.backend)
            detailValue("Device ID", slot.deviceId.isEmpty ? "未提供" : slot.deviceId)
            detailValue("Status", slot.statusChinese)
        }
        .padding(12)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
    }

    private func detailValue(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(StarryTheme.textMuted)
            Text(value)
                .font(.system(size: 11))
                .foregroundStyle(StarryTheme.textPrimary)
                .lineLimit(2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var lockControls: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("锁定设置")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(StarryTheme.textSecondary)
            HStack(spacing: 10) {
                Picker("Role", selection: $lockedRole) {
                    Text("Planner").tag("planner")
                    Text("Coder").tag("coder")
                    Text("Reviewer").tag("reviewer")
                    Text("General").tag("general")
                    if !["planner", "coder", "reviewer", "general"].contains(lockedRole) && !lockedRole.isEmpty {
                        Text(lockedRole).tag(lockedRole)
                    }
                }
                .pickerStyle(.menu)

                Picker("Backend", selection: $lockedBackend) {
                    Text("自动推荐").tag("")
                    ForEach(backendOptions) { backend in
                        Text(backend.label)
                            .tag(backend.id)
                    }
                }
                .pickerStyle(.menu)

                Button("保存锁定") {
                    Task {
                        await store.patchBinding(
                            slotId: slot.slotId,
                            role: lockedRole,
                            backend: lockedBackend
                        )
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
            }
            if slot.role != "coder" {
                Button("设为默认 Planner") {
                    Task {
                        await store.patchBinding(slotId: slot.slotId, isDefaultPlanner: true)
                    }
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private var actionSection: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("操作")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(StarryTheme.textSecondary)
            HStack(spacing: 8) {
                Button("健康探测") {
                    Task {
                        healthResult = await store.probeSlotHealth(slotId: slot.slotId)
                    }
                }
                .buttonStyle(.bordered)
                Button("同步 Worker") {
                    Task {
                        await store.syncWorker(slotId: slot.slotId)
                    }
                }
                .buttonStyle(.bordered)
                if slot.hasTerminalBackend {
                    Button("打开 CLI 终端") {
                        store.openTerminal(for: slot.slotId)
                        dismiss()
                    }
                    .buttonStyle(.bordered)
                }
                if !slot.tailscaleIp.isEmpty {
                    Button("RustDesk 远程画面") {
                        Task {
                            await store.openRustDesk(target: slot.tailscaleIp, metaKey: slot.slotId)
                        }
                    }
                    .buttonStyle(.bordered)
                }
                if !slotPrimaryApp(slot).isEmpty {
                    Button("打开桌面软件") {
                        Task {
                            await store.openLocalApp(slotPrimaryApp(slot))
                        }
                    }
                    .buttonStyle(.bordered)
                }
            }
            if let healthResult {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Image(systemName: healthResult.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                        Text(healthResult.summary)
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .foregroundStyle(healthResult.ok ? StarryTheme.green : StarryTheme.rose)
                    Text(healthResult.raw)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .textSelection(.enabled)
                        .lineLimit(6)
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(healthResult.ok ? StarryTheme.greenSoft : StarryTheme.roseSoft)
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }
        }
    }

    private var logsSection: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text("最近日志")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textSecondary)
                Spacer()
                if !isBuiltinSlot(slot.slotId) {
                    Button("删除自定义节点", role: .destructive) {
                        showDeleteAlert = true
                    }
                    .font(.system(size: 10, weight: .medium))
                    .buttonStyle(.borderless)
                }
            }
            ScrollView {
                Text(slot.logs.suffix(8).joined(separator: "\n"))
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
            }
            .frame(height: 96)
            .background(StarryTheme.card)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.border))
        }
    }

    private var backendOptions: [BackendOption] {
        var options = slot.availableBackends + store.backendsCatalog
        if !lockedBackend.isEmpty, !options.contains(where: { $0.id == lockedBackend }) {
            options.append(BackendOption(id: lockedBackend, label: lockedBackend))
        }
        var seen = Set<String>()
        return options.filter { backend in
            seen.insert(backend.id).inserted
        }
    }

    private var sheetSlotColor: Color {
        if !slot.isOnline {
            return StarryTheme.textMuted
        }
        return slot.status.lowercased() == "busy" ? StarryTheme.amber : StarryTheme.green
    }
}

// MARK: - Add agent sheet

struct AddAgentSheet: View {
    @ObservedObject var store: WorkbenchStore
    @Environment(\.dismiss) private var dismiss
    @State private var slotId = ""
    @State private var displayName = ""
    @State private var role: String
    @State private var mode = "local"
    @State private var backendChoice = "auto"
    @State private var customBackend = ""
    @State private var subdir = ""
    @State private var setDefaultPlanner = false
    @State private var remoteCommand: String?

    init(store: WorkbenchStore) {
        self.store = store
        _role = State(initialValue: store.addAgentInitialRole)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("添加 Agent 节点")
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)

            Form {
                TextField("slot_id", text: $slotId)
                TextField("显示名称", text: $displayName)

                Picker("角色", selection: $role) {
                    Text("Planner").tag("planner")
                    Text("Coder").tag("coder")
                    Text("Reviewer").tag("reviewer")
                }
                Picker("模式", selection: $mode) {
                    Text("本机").tag("local")
                    Text("远程").tag("remote")
                }
                .pickerStyle(.segmented)

                Picker("Backend", selection: $backendChoice) {
                    Text("自动").tag("auto")
                    Text("cli:agy").tag("cli:agy")
                    Text("cli:codex").tag("cli:codex")
                    Text("cli:gemini").tag("cli:gemini")
                    Text("api").tag("api")
                    Text("自定义…").tag("custom")
                }
                if backendChoice == "custom" {
                    TextField("自定义 backend", text: $customBackend)
                }
                TextField("subdir", text: $subdir)
                Toggle("设为默认 Planner", isOn: $setDefaultPlanner)
                    .disabled(role == "coder")
            }
            .formStyle(.grouped)

            if let remoteCommand {
                VStack(alignment: .leading, spacing: 8) {
                    Text("远程 Worker 接入命令")
                        .font(.system(size: 12, weight: .semibold))
                    Text(redactedRemoteCommand(remoteCommand))
                        .font(.system(size: 10, design: .monospaced))
                        .textSelection(.enabled)
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(StarryTheme.terminalBg)
                        .foregroundStyle(StarryTheme.terminalText)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                    HStack {
                        Button("复制命令") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(redactedRemoteCommand(remoteCommand), forType: .string)
                            store.showToast("已复制脱敏接入命令")
                        }
                        .buttonStyle(.bordered)
                        Spacer()
                        Button("完成") {
                            dismiss()
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(StarryTheme.accent)
                    }
                }
            } else {
                HStack {
                    Spacer()
                    Button("取消") {
                        dismiss()
                    }
                    .keyboardShortcut(.cancelAction)
                    Button("创建绑定") {
                        createBinding()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                    .disabled(slotId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
        .padding(22)
        .frame(width: 540)
        .background(StarryTheme.bg)
    }

    private func createBinding() {
        let backend: String
        switch backendChoice {
        case "auto":
            backend = ""
        case "custom":
            backend = customBackend.trimmingCharacters(in: .whitespacesAndNewlines)
        default:
            backend = backendChoice
        }
        Task {
            remoteCommand = await store.createBinding(
                slotId: slotId.trimmingCharacters(in: .whitespacesAndNewlines),
                displayName: displayName.trimmingCharacters(in: .whitespacesAndNewlines),
                role: role,
                backend: backend,
                mode: mode,
                subdir: subdir.trimmingCharacters(in: .whitespacesAndNewlines),
                setDefault: role == "coder" ? false : setDefaultPlanner
            )
            if remoteCommand == nil {
                dismiss()
            }
        }
    }
}

private func redactedRemoteCommand(_ command: String) -> String {
    var tokens = command.split(separator: " ", omittingEmptySubsequences: true).map(String.init)
    var maskNext = false
    for index in tokens.indices {
        if maskNext {
            tokens[index] = "<HUB_TOKEN>"
            maskNext = false
            continue
        }
        let lower = tokens[index].lowercased()
        if lower == "--token" || lower == "--hub-token" || lower == "--hub_token" || lower == "-t" {
            maskNext = true
        } else if lower.contains("token=") {
            if let equals = tokens[index].firstIndex(of: "=") {
                tokens[index] = String(tokens[index].prefix(through: equals)) + "<HUB_TOKEN>"
            }
        }
    }
    return tokens.joined(separator: " ")
}

// MARK: - Chat workspace sheet

struct ChatWorkspaceSheet: View {
    @ObservedObject var store: WorkbenchStore
    let chat: MasterChat
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("绑定工作区")
                .font(.system(size: 18, weight: .semibold))
            Text(chat.workspacePath.isEmpty ? "当前未绑定工作区" : chat.workspacePath)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(StarryTheme.textSecondary)
                .lineLimit(2)

            List {
                Button {
                    bind("")
                } label: {
                    workspaceRow(title: "工作区根目录", path: "", isActive: chat.workspacePath.isEmpty)
                }
                .buttonStyle(.plain)

                Section("已引入本地工作区") {
                    ForEach(store.workspaces) { workspace in
                        Button {
                            bind(workspace.path)
                        } label: {
                            workspaceRow(title: workspace.name, path: workspace.path, isActive: chat.workspacePath == workspace.path)
                        }
                        .buttonStyle(.plain)
                    }
                }

                Section("桌面项目目录") {
                    ForEach(store.desktopDirs) { directory in
                        Button {
                            bind(directory.path)
                        } label: {
                            workspaceRow(title: directory.name, path: directory.path, isActive: chat.workspacePath == directory.path)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .listStyle(.inset)

            HStack {
                Button("＋ 引入本地文件夹…") {
                    Task {
                        await store.pickLocalFolder(bindChat: chat)
                    }
                }
                Button("清除绑定") {
                    bind("")
                }
                Spacer()
                Button("关闭") {
                    dismiss()
                }
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(18)
        .frame(width: 520, height: 520)
        .background(StarryTheme.bg)
    }

    private func workspaceRow(title: String, path: String, isActive: Bool) -> some View {
        HStack(spacing: 8) {
            Image(systemName: isActive ? "checkmark.circle.fill" : "folder")
                .foregroundStyle(isActive ? StarryTheme.accent : StarryTheme.textMuted)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                if !path.isEmpty {
                    Text(path)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(StarryTheme.textMuted)
                        .lineLimit(1)
                }
            }
            Spacer()
        }
        .padding(.vertical, 3)
    }

    private func bind(_ path: String) {
        Task {
            await store.bindChatWorkspace(chat, path: path)
            dismiss()
        }
    }
}

// MARK: - Rename sheet

struct RenameChatSheet: View {
    @ObservedObject var store: WorkbenchStore
    let chat: MasterChat
    @Environment(\.dismiss) private var dismiss
    @State private var title: String

    init(store: WorkbenchStore, chat: MasterChat) {
        self.store = store
        self.chat = chat
        _title = State(initialValue: chat.title)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("重命名对话")
                .font(.system(size: 18, weight: .semibold))
            TextField("标题", text: $title)
                .textFieldStyle(.roundedBorder)
                .onSubmit {
                    save()
                }
            HStack {
                Spacer()
                Button("取消") {
                    dismiss()
                }
                .keyboardShortcut(.cancelAction)
                Button("保存") {
                    save()
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
                .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 380)
        .background(StarryTheme.bg)
    }

    private func save() {
        let value = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else {
            return
        }
        Task {
            await store.renameChat(chat, title: value)
            dismiss()
        }
    }
}


private struct PaletteApp: Identifiable {
    let title: String
    let id: String
}

// MARK: - Command palette

struct CommandPaletteSheet: View {
    @ObservedObject var store: WorkbenchStore
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @FocusState private var searchFocused: Bool

    private var normalizedQuery: String {
        query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(StarryTheme.textMuted)
                TextField("搜索命令、节点或工作区…", text: $query)
                    .textFieldStyle(.plain)
                    .focused($searchFocused)
                    .onSubmit {
                        executeFirstMatch()
                    }
                Text("⌘K")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(StarryTheme.textMuted)
            }
            .padding(12)
            .background(StarryTheme.sidebarBg)

            Divider()
                .overlay(StarryTheme.border)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 3) {
                    Section("工作台") {
                        paletteButton("CLI 直控（对话）", icon: "bubble.left.and.bubble.right", match: "chat") {
                            store.selectedTab = .cliDirect
                            store.cliSubMode = .chat
                            close()
                        }
                        paletteButton("双端交流", icon: "arrow.left.arrow.right", match: "duo") {
                            store.selectedTab = .duo
                            close()
                        }
                        paletteButton("CLI 直控（终端 PTY）", icon: "terminal", match: "cli") {
                            store.selectedTab = .cliDirect
                            store.cliSubMode = .terminal
                            close()
                        }
                        paletteButton("远程桌面", icon: "desktopcomputer", match: "remote") {
                            store.selectedTab = .remote
                            close()
                        }
                    }

                    Section("快捷操作") {
                        paletteButton("新对话", icon: "plus.bubble", match: "新对话") {
                            Task {
                                _ = await store.createChat(brain: "codex", title: "新对话", workspacePath: store.selectedWorkspace.isEmpty ? nil : store.selectedWorkspace)
                            }
                            close()
                        }
                        paletteButton("引入本地文件夹…", icon: "folder.badge.plus", match: "引入") {
                            Task {
                                await store.pickLocalFolder()
                            }
                            close()
                        }
                        paletteButton("添加 Planner", icon: "person.badge.plus", match: "planner") {
                            store.addAgentInitialRole = "planner"
                            store.showAddAgentSheet = true
                            close()
                        }
                        paletteButton("添加 Coder", icon: "person.badge.plus", match: "coder") {
                            store.addAgentInitialRole = "coder"
                            store.showAddAgentSheet = true
                            close()
                        }
                        paletteButton("检测全部远程延迟", icon: "waveform.path.ecg", match: "延迟") {
                            Task {
                                await store.probeAllRemote()
                            }
                            close()
                        }
                        paletteButton("刷新并重连", icon: "arrow.clockwise", match: "刷新") {
                            Task {
                                await store.bootstrap()
                            }
                            close()
                        }
                    }

                    let matchingSlots = store.slots.filter { matches($0.label, $0.slotId, $0.role) }
                    if !matchingSlots.isEmpty {
                        Section("节点") {
                            ForEach(matchingSlots) { slot in
                                Button {
                                    store.selectedSlotId = slot.slotId
                                    close()
                                } label: {
                                    paletteRow(title: slot.label, subtitle: slot.slotId, icon: "cpu")
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    let apps = [
                        PaletteApp(title: "Antigravity", id: "antigravity"),
                        PaletteApp(title: "Codex", id: "codex"),
                        PaletteApp(title: "Gemini", id: "gemini"),
                        PaletteApp(title: "RustDesk", id: "rustdesk")
                    ].filter { matches($0.title, $0.id) }
                    if !apps.isEmpty {
                        Section("桌面应用") {
                            ForEach(apps) { app in
                                Button {
                                    Task {
                                        if app.id == "rustdesk" {
                                            await store.openRustDesk(target: "")
                                        } else {
                                            await store.openLocalApp(app.id)
                                        }
                                    }
                                    close()
                                } label: {
                                    paletteRow(title: app.title, subtitle: "打开应用", icon: "macwindow")
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    let matchingWorkspaces = store.workspaces.filter { matches($0.name, $0.path) }
                    if !matchingWorkspaces.isEmpty {
                        Section("工作区") {
                            ForEach(matchingWorkspaces) { workspace in
                                Button {
                                    store.selectedWorkspace = workspace.path
                                    close()
                                } label: {
                                    paletteRow(title: workspace.name, subtitle: workspace.path, icon: "folder")
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
                .padding(10)
            }
        }
        .frame(width: 520, height: 520)
        .background(StarryTheme.bg)
        .onAppear {
            searchFocused = true
        }
    }

    @ViewBuilder
    private func paletteButton(_ title: String, icon: String, match: String, action: @escaping () -> Void) -> some View {
        if normalizedQuery.isEmpty || match.lowercased().contains(normalizedQuery) || title.lowercased().contains(normalizedQuery) {
            Button(action: action) {
                paletteRow(title: title, subtitle: "", icon: icon)
            }
            .buttonStyle(.plain)
        }
    }

    private func paletteRow(title: String, subtitle: String, icon: String) -> some View {
        HStack(spacing: 9) {
            Image(systemName: icon)
                .frame(width: 18)
                .foregroundStyle(StarryTheme.accent)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(StarryTheme.textPrimary)
                if !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 10))
                        .foregroundStyle(StarryTheme.textMuted)
                        .lineLimit(1)
                }
            }
            Spacer()
            Image(systemName: "return")
                .font(.system(size: 10))
                .foregroundStyle(StarryTheme.textMuted)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }

    private func matches(_ values: String...) -> Bool {
        guard !normalizedQuery.isEmpty else {
            return true
        }
        return values.contains { $0.lowercased().contains(normalizedQuery) }
    }

    private func executeFirstMatch() {
        if normalizedQuery.isEmpty {
            return
        }
        if normalizedQuery.contains("终端") || normalizedQuery == "cli" {
            store.selectedTab = .cliDirect
            store.cliSubMode = .terminal
        } else if normalizedQuery.contains("远程") || normalizedQuery == "remote" {
            store.selectedTab = .remote
        } else if normalizedQuery.contains("双端") || normalizedQuery == "duo" {
            store.selectedTab = .duo
        } else {
            store.selectedTab = .cliDirect
            store.cliSubMode = .chat
        }
        close()
    }

    private func close() {
        store.showCommandPalette = false
        dismiss()
    }
}

// MARK: - Pending review handoff sheet

struct PendingReviewsSheet: View {
    @ObservedObject var store: WorkbenchStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text("待审查任务")
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                    Text("复制审查包或交接给 Planner 后，再提交审查结论。")
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.textSecondary)
                }
                Spacer()
                Button("关闭") {
                    dismiss()
                }
                .keyboardShortcut(.cancelAction)
            }

            if store.pendingReviews.isEmpty {
                ContentUnavailableView("暂无待审查任务", systemImage: "checkmark.seal", description: Text("新的 waiting_review 任务会出现在这里。"))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(store.pendingReviews) { item in
                            PendingReviewCard(store: store, item: item)
                        }
                    }
                }
            }
        }
        .padding(22)
        .frame(width: 640, height: 560)
        .background(StarryTheme.bg)
    }
}

private struct PendingReviewCard: View {
    @ObservedObject var store: WorkbenchStore
    let item: PendingReviewItem
    @State private var showDetails = false

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "checkmark.seal.fill")
                    .foregroundStyle(StarryTheme.amber)
                VStack(alignment: .leading, spacing: 3) {
                    Text(item.title.isEmpty ? item.subtaskId : item.title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                    Text(item.requirement.isEmpty ? "未提供流水线需求" : item.requirement)
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .lineLimit(2)
                }
                Spacer(minLength: 8)
                Text(item.coderSlotId.isEmpty ? "Coder 未标注" : item.coderSlotId)
                    .font(.system(size: 10, weight: .medium, design: .rounded))
                    .foregroundStyle(StarryTheme.accent)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 4)
                    .background(StarryTheme.accentSoft)
                    .clipShape(Capsule())
            }

            if !item.description.isEmpty {
                Text(item.description)
                    .font(.system(size: 11))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .lineLimit(3)
            }

            detailBlock(title: "预写审查清单", text: item.acceptance.isEmpty ? "未提供" : item.acceptance, monospaced: false)

            DisclosureGroup("测试结果与 Diff 预览", isExpanded: $showDetails) {
                VStack(alignment: .leading, spacing: 7) {
                    detailBlock(title: "测试结果", text: item.testOutput.isEmpty ? "未提供" : item.testOutput, monospaced: true)
                    detailBlock(title: "Diff", text: item.diff.isEmpty ? "未提供" : item.diff, monospaced: true)
                }
                .padding(.top, 5)
            }
            .font(.system(size: 11, weight: .medium))
            .foregroundStyle(StarryTheme.textSecondary)

            HStack(spacing: 8) {
                Button("复制审查包") {
                    store.copyReviewPacket(item)
                }
                .buttonStyle(.bordered)

                Button("送入 Planner 对话") {
                    Task {
                        await store.sendReviewPacketToPlanner(item)
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)

                Spacer(minLength: 0)

                Button("打回（REJECT）") {
                    Task {
                        await store.submitReviewDecision(item, decision: "REJECT")
                    }
                }
                .buttonStyle(.bordered)
                .tint(StarryTheme.rose)

                Button("通过（PASS）") {
                    Task {
                        await store.submitReviewDecision(item, decision: "PASS")
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.green)
            }
        }
        .padding(12)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.borderStrong))
        .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
    }

    private func detailBlock(title: String, text: String, monospaced: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(StarryTheme.textMuted)
            Text(text)
                .font(.system(size: 10, design: monospaced ? .monospaced : .default))
                .foregroundStyle(StarryTheme.textSecondary)
                .textSelection(.enabled)
                .lineLimit(monospaced ? 8 : 5)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(8)
        .background(StarryTheme.sidebarBg.opacity(0.72))
        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
    }
}

// MARK: - Settings

struct SettingsView: View {
    enum SettingsTab: String, CaseIterable, Identifiable {
        case general = "通用与后端"
        case accounts = "账号配置"
        case pairing = "手机配对"

        var id: String { rawValue }
    }

    @ObservedObject var store: WorkbenchStore
    @State private var selectedTab: SettingsTab = .general
    @State private var selectedRepoPath = ""
    @State private var pairURL = ""
    @State private var showPairingQR = false

    // Add CLI account state
    @State private var newCliPlatform = "agy"
    @State private var newCliLabel = ""
    @State private var newCliIsolated = true
    @State private var newCliSharesGui = false
    @State private var newCliEndpointKind = "cli"
    @State private var newCliAccountSource = "official"
    @State private var newCliRelayUrl = ""
    @State private var accountKindFilter = "all"
    @State private var addingCliAccount = false

    // Add API provider state
    @State private var newApiName = ""
    @State private var newApiBaseUrl = ""
    @State private var newApiKey = ""
    @State private var newApiModel = ""
    @State private var apiProbeMessage = ""
    @State private var apiProbeOk = false
    @State private var probingApi = false
    @State private var savingApi = false

    var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider().overlay(StarryTheme.border)

            Group {
                switch selectedTab {
                case .general:
                    generalTab
                case .accounts:
                    accountsTab
                case .pairing:
                    pairingTab
                }
            }
        }
        .frame(minWidth: 780, idealWidth: 820, maxWidth: 960, minHeight: 640, idealHeight: 700)
        .background(StarryTheme.bg)
        .onAppear {
            selectedRepoPath = store.repoPath
            let macIP = store.remoteInfo.macTailscaleIp.trimmingCharacters(in: .whitespacesAndNewlines)
            pairURL = macIP.isEmpty ? store.serverURLString : "http://\(macIP):\(store.port)"
            showPairingQR = false
            Task {
                await store.refreshCliAccounts()
                await store.refreshApiProviders()
            }
        }
    }

    private var headerBar: some View {
        HStack(spacing: 12) {
            Image(systemName: "sparkles.rectangle.stack")
                .font(.system(size: 22))
                .foregroundStyle(StarryTheme.accent)
            VStack(alignment: .leading, spacing: 2) {
                Text(AppInfo.displayName)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Text(AppInfo.versionBadge)
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(StarryTheme.accent)
            }
            Spacer()
            Picker("", selection: $selectedTab) {
                ForEach(SettingsTab.allCases) { tab in
                    Text(tab.rawValue).tag(tab)
                }
            }
            .pickerStyle(.segmented)
            .frame(width: 280)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(StarryTheme.card)
    }

    private var generalTab: some View {
        Form {
            Section("项目与服务") {
                HStack {
                    TextField("仓库路径", text: $store.repoPath)
                        .textFieldStyle(.roundedBorder)
                    Button("选择目录…") {
                        chooseRepositoryDirectory()
                    }
                    Button("在 Finder 中打开") {
                        store.openRepoInFinder()
                    }
                }
                LabeledContent("Server URL", value: store.serverURLString)
            }

            Section("后端") {
                Toggle("自动启动本地后端 (start_local.py)", isOn: $store.autoStartBackend)
                HStack {
                    Text("HUB_TOKEN")
                    Spacer()
                    Text(store.hasHubToken ? "已从 .env 读取（已隐藏）" : "未检测到")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(store.hasHubToken ? StarryTheme.green : StarryTheme.rose)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background((store.hasHubToken ? StarryTheme.green : StarryTheme.rose).opacity(0.12))
                        .clipShape(Capsule())
                }
            }

            HStack {
                Spacer()
                Button("保存并重连") {
                    Task {
                        await store.reconnectWithSettings(
                            repoPath: store.repoPath,
                            autoStart: store.autoStartBackend
                        )
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
            }
        }
        .formStyle(.grouped)
        .padding(12)
    }

    private var accountsTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                cliAccountsSection
                Divider().overlay(StarryTheme.border)
                apiProvidersSection
            }
            .padding(18)
        }
    }

    private var cliAccountsSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("本地 CLI 订阅账号")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Text("支持同平台保存多个隔离账号；开启「同号互斥」后，若本机对应桌面端正在运行则禁止启动 CLI，避免封号。")
                    .font(.system(size: 11))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(alignment: .center, spacing: 8) {
                    Picker("类型筛选", selection: $accountKindFilter) {
                        Text("全部").tag("all")
                        Text("Agent GUI 端").tag("gui")
                        Text("Agent CLI 端").tag("cli")
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(minWidth: 210, idealWidth: 260, maxWidth: .infinity, alignment: .leading)
                    .layoutPriority(1)

                    Button {
                        Task { await store.discoverLocalAccounts() }
                    } label: {
                        Label("探测本机", systemImage: "sparkle.magnifyingglass")
                            .font(.system(size: 11))
                    }
                    .buttonStyle(.bordered)
                    .fixedSize()

                    Button {
                        Task { await store.refreshCliAccounts() }
                    } label: {
                        Label("刷新状态", systemImage: "arrow.clockwise")
                            .font(.system(size: 11))
                    }
                    .buttonStyle(.bordered)
                    .fixedSize()
                }
            }

            if store.cliAccounts.isEmpty {
                Text("暂无 CLI 账号配置，请在下方添加。")
                    .font(.system(size: 12))
                    .foregroundStyle(StarryTheme.textMuted)
                    .padding(.vertical, 8)
            } else {
                VStack(spacing: 10) {
                    ForEach(store.cliAccounts.filter { accountKindFilter == "all" || $0.endpointKind == accountKindFilter }) { account in
                        cliAccountCard(account)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 10) {
                Text(newCliEndpointKind == "gui" ? "添加 GUI 桌面端" : "添加 CLI 账号")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)

                HStack(spacing: 10) {
                    Picker("平台", selection: $newCliPlatform) {
                        Text("Antigravity (agy)").tag("agy")
                        Text("Codex").tag("codex")
                        Text("Claude Code").tag("claude")
                        Text("Gemini CLI").tag("gemini")
                        Text("WorkBuddy").tag("codebuddy")
                    }
                    .frame(minWidth: 170, idealWidth: 190, maxWidth: 220)
                    .fixedSize(horizontal: true, vertical: false)

                    TextField("账号别名（如：主力号 / 备用号2）", text: $newCliLabel)
                        .textFieldStyle(.roundedBorder)
                        .layoutPriority(1)
                }

                HStack(spacing: 10) {
                    Picker("类型", selection: $newCliEndpointKind) {
                        Text("Agent CLI 端").tag("cli")
                        Text("Agent GUI 端").tag("gui")
                    }
                    .onChange(of: newCliEndpointKind) { _, value in
                        if value == "gui" {
                            newCliSharesGui = true
                        } else {
                            newCliIsolated = true
                        }
                    }

                    Picker("来源", selection: $newCliAccountSource) {
                        Text("官方账号").tag("official")
                        Text("中转站").tag("relay")
                    }
                    if newCliAccountSource == "relay" {
                        TextField("中转站地址（可选）", text: $newCliRelayUrl)
                            .textFieldStyle(.roundedBorder)
                    }
                }

                if newCliEndpointKind == "cli" {
                    VStack(alignment: .leading, spacing: 6) {
                        Toggle("创建独立隔离配置目录（推荐，支持同平台多账号）", isOn: $newCliIsolated)
                            .font(.system(size: 11))
                        Toggle("与桌面 GUI 共用同一账号（启用防封互斥）", isOn: $newCliSharesGui)
                            .font(.system(size: 11))
                    }
                }

                HStack {
                    Spacer()
                    Button(addingCliAccount ? "添加中…" : (newCliEndpointKind == "gui" ? "＋ 添加 GUI 桌面端" : "＋ 添加 CLI 账号")) {
                        let label = newCliLabel.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !label.isEmpty else { return }
                        addingCliAccount = true
                        let guiApp = defaultGuiAppName(for: newCliPlatform)
                        Task {
                            let ok = await store.createCliAccount(
                                platform: newCliPlatform,
                                label: label,
                                isolated: newCliEndpointKind == "gui" ? false : newCliIsolated,
                                sharesGuiAccount: newCliEndpointKind == "gui" ? true : newCliSharesGui,
                                guiAppName: newCliEndpointKind == "gui" ? guiApp : (newCliSharesGui ? guiApp : ""),
                                endpointKind: newCliEndpointKind,
                                accountSource: newCliAccountSource,
                                relayUrl: newCliRelayUrl.trimmingCharacters(in: .whitespacesAndNewlines)
                            )
                            addingCliAccount = false
                            if ok {
                                newCliLabel = ""
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                    .disabled(addingCliAccount || newCliLabel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding(12)
            .background(StarryTheme.card)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.border))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
    }

    private func cliAccountCard(_ account: CliAccount) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Circle()
                    .fill(account.canRun ? (account.authOk ? StarryTheme.green : StarryTheme.amber) : StarryTheme.rose)
                    .frame(width: 8, height: 8)

                Text(account.label)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)

                statusTag(account.platformTitle, color: StarryTheme.accent, bg: StarryTheme.accentSoft)
                statusTag(account.sourceTitle, color: StarryTheme.green, bg: StarryTheme.greenSoft)
                statusTag(account.kindTitle, color: StarryTheme.accent, bg: StarryTheme.accentSoft)

                if account.isActive {
                    statusTag("当前启用", color: StarryTheme.green, bg: StarryTheme.greenSoft)
                }

                statusTag(
                    account.authOk ? "已登录" : "未登录/缺凭证",
                    color: account.authOk ? StarryTheme.green : StarryTheme.amber,
                    bg: account.authOk ? StarryTheme.greenSoft : StarryTheme.amberSoft
                )

                if account.guiRunning {
                    statusTag("GUI 运行中·已互斥锁定", color: StarryTheme.rose, bg: StarryTheme.roseSoft)
                } else if account.cliLocked {
                    statusTag("CLI 执行中·已锁", color: StarryTheme.amber, bg: StarryTheme.amberSoft)
                }

                Spacer()

                Text("调用 \(account.calls) 次" + (account.failures > 0 ? " · 失败 \(account.failures)" : ""))
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
            }

            HStack(spacing: 10) {
                Text(account.profileDir.isEmpty ? "配置目录：系统默认" : "隔离目录：\(account.profileDir)")
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .lineLimit(1)
                Spacer()
            }

            if account.accountSource == "relay", !account.relayUrl.isEmpty {
                Text("中转站地址：\(account.relayUrl)")
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .lineLimit(1)
            }

            if !account.lockReason.isEmpty {
                HStack(spacing: 8) {
                    Text(account.lockReason)
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.rose)
                    Spacer()
                    if account.guiRunning, let appKey = guiAppKey(for: account.platform) {
                        Button("关闭桌面端") {
                            Task { await store.quitLocalApp(appKey) }
                        }
                        .font(.system(size: 11))
                        .buttonStyle(.bordered)
                    }
                }
                .padding(8)
                .background(StarryTheme.roseSoft.opacity(0.6))
                .clipShape(RoundedRectangle(cornerRadius: 6))
            }

            HStack(spacing: 10) {
                Toggle("同号 GUI 互斥保护", isOn: Binding(
                    get: { account.sharesGuiAccount },
                    set: { value in
                        Task { await store.toggleCliAccountGuiMutex(id: account.id, sharesGuiAccount: value) }
                    }
                ))
                .font(.system(size: 11))
                .toggleStyle(.checkbox)

                Spacer()

                if account.endpointKind == "gui" {
                    Button("打开桌面软件") {
                        if let appKey = guiAppKey(for: account.platform) {
                            Task { await store.openLocalApp(appKey) }
                        }
                    }
                    .font(.system(size: 11))
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                } else {
                    Button("打开对应终端") {
                        Task { await store.launchCliAccountTerminal(id: account.id) }
                    }
                    .font(.system(size: 11))
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                }

                Button("终端登录") {
                    Task { await store.loginCliAccount(id: account.id) }
                }
                .font(.system(size: 11))
                .buttonStyle(.bordered)

                if !account.isActive {
                    Button("设为启用") {
                        Task { await store.activateCliAccount(id: account.id) }
                    }
                    .font(.system(size: 11))
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                }

                Button("删除") {
                    Task { await store.deleteCliAccount(id: account.id) }
                }
                .font(.system(size: 11))
                .foregroundStyle(StarryTheme.rose)
                .buttonStyle(.bordered)
            }
        }
        .padding(12)
        .background(account.isActive ? StarryTheme.accentSoft.opacity(0.25) : StarryTheme.card)
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(account.isActive ? StarryTheme.accent.opacity(0.5) : StarryTheme.border)
        )
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private var apiProvidersSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("API 添加（收口配置）")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)

            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    TextField("名称（如：DeepSeek）", text: $newApiName)
                        .textFieldStyle(.roundedBorder)
                    TextField("Base URL（如：https://api.deepseek.com）", text: $newApiBaseUrl)
                        .textFieldStyle(.roundedBorder)
                }

                HStack(spacing: 10) {
                    SecureField("API Key", text: $newApiKey)
                        .textFieldStyle(.roundedBorder)
                    TextField("默认模型（可选）", text: $newApiModel)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 190)
                }

                HStack(spacing: 10) {
                    if !apiProbeMessage.isEmpty {
                        Text(apiProbeMessage)
                            .font(.system(size: 11))
                            .foregroundStyle(apiProbeOk ? StarryTheme.green : StarryTheme.rose)
                    }
                    Spacer()
                    Button(probingApi ? "测活中…" : "测试连通") {
                        let base = newApiBaseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
                        let key = newApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !base.isEmpty, !key.isEmpty else { return }
                        probingApi = true
                        Task {
                            let res = await store.probeApiProvider(baseUrl: base, apiKey: key)
                            probingApi = false
                            apiProbeOk = res.ok
                            apiProbeMessage = res.message
                            if res.ok && newApiModel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !res.recommendedModel.isEmpty {
                                newApiModel = res.recommendedModel
                            }
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(probingApi || newApiBaseUrl.isEmpty || newApiKey.isEmpty)

                    Button(savingApi ? "保存中…" : "＋ 添加 API") {
                        let name = newApiName.trimmingCharacters(in: .whitespacesAndNewlines)
                        let base = newApiBaseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
                        let key = newApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !name.isEmpty, !base.isEmpty, !key.isEmpty else { return }
                        savingApi = true
                        Task {
                            let ok = await store.createApiProvider(
                                name: name,
                                baseUrl: base,
                                apiKey: key,
                                defaultModel: newApiModel.trimmingCharacters(in: .whitespacesAndNewlines)
                            )
                            savingApi = false
                            if ok {
                                newApiName = ""
                                newApiBaseUrl = ""
                                newApiKey = ""
                                newApiModel = ""
                                apiProbeMessage = ""
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                    .disabled(savingApi || newApiName.isEmpty || newApiBaseUrl.isEmpty || newApiKey.isEmpty)
                }
            }
            .padding(12)
            .background(StarryTheme.card)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.border))
            .clipShape(RoundedRectangle(cornerRadius: 8))

            if !store.apiProviders.isEmpty {
                VStack(spacing: 6) {
                    ForEach(store.apiProviders) { item in
                        HStack(spacing: 10) {
                            Circle()
                                .fill(item.enabled ? StarryTheme.green : StarryTheme.textMuted)
                                .frame(width: 7, height: 7)
                            Text(item.name)
                                .font(.system(size: 12, weight: .semibold))
                            Text(item.maskedKey)
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(StarryTheme.textMuted)
                            if !item.defaultModel.isEmpty {
                                statusTag(item.defaultModel, color: StarryTheme.textSecondary, bg: StarryTheme.bg)
                            }
                            Spacer()
                            Button(item.enabled ? "停用" : "启用") {
                                Task { await store.toggleApiProvider(id: item.id, enabled: !item.enabled) }
                            }
                            .font(.system(size: 11))
                            .buttonStyle(.bordered)
                            Button("删除") {
                                Task { await store.deleteApiProvider(id: item.id) }
                            }
                            .font(.system(size: 11))
                            .foregroundStyle(StarryTheme.rose)
                            .buttonStyle(.bordered)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(StarryTheme.card)
                        .overlay(RoundedRectangle(cornerRadius: 7).stroke(StarryTheme.border))
                        .clipShape(RoundedRectangle(cornerRadius: 7))
                    }
                }
            }
        }
    }

    private var pairingTab: some View {
        Form {
            Section("手机配对二维码（iOS elysia mobile）") {
                VStack(alignment: .leading, spacing: 10) {
                    Text("用自己的 iPhone 扫描二维码，快速填入工作台地址和配对信息。")
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.textSecondary)

                    TextField("服务器地址", text: $pairURL)
                        .textFieldStyle(.roundedBorder)

                    Button(showPairingQR ? "隐藏二维码" : "显示配对二维码") {
                        showPairingQR.toggle()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                    .disabled(store.pairingQRString(serverURL: pairURL) == nil && !showPairingQR)

                    if showPairingQR,
                       let pairingString = store.pairingQRString(serverURL: pairURL),
                       let qrImage = generateQRCode(from: pairingString) {
                        VStack(spacing: 9) {
                            Image(nsImage: qrImage)
                                .interpolation(.none)
                                .resizable()
                                .frame(width: 220, height: 220)
                        }
                        .padding(12)
                        .background(Color.white)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.borderStrong))

                        Text("二维码包含 HUB_TOKEN，仅限使用你自己的 iPhone 扫描，切勿截图外传。")
                            .font(.system(size: 10))
                            .foregroundStyle(StarryTheme.amber)
                            .fixedSize(horizontal: false, vertical: true)
                    } else if !store.hasHubToken {
                        Text("检测到 HUB_TOKEN 后才可生成配对二维码。")
                            .font(.system(size: 10))
                            .foregroundStyle(StarryTheme.textMuted)
                    }
                }
            }
        }
        .formStyle(.grouped)
        .padding(12)
    }

    private func statusTag(_ text: String, color: Color, bg: Color) -> some View {
        Text(text)
            .font(.system(size: 10, weight: .medium))
            .foregroundStyle(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(bg)
            .clipShape(Capsule())
    }

    private func defaultGuiAppName(for platform: String) -> String {
        switch platform {
        case "agy": return "Antigravity"
        case "codex": return "Codex"
        case "gemini": return "Gemini"
        default: return ""
        }
    }

    private func guiAppKey(for platform: String) -> String? {
        switch platform {
        case "agy": return "antigravity"
        case "codex": return "codex"
        case "gemini": return "gemini"
        default: return nil
        }
    }

    private func generateQRCode(from value: String) -> NSImage? {
        guard let data = value.data(using: .utf8) else {
            return nil
        }
        let filter = CIFilter.qrCodeGenerator()
        filter.message = data
        filter.correctionLevel = "M"
        guard let output = filter.outputImage,
              let cgImage = CIContext().createCGImage(output, from: output.extent.integral) else {
            return nil
        }

        let size = NSSize(width: 220, height: 220)
        let image = NSImage(size: size)
        image.lockFocus()
        NSColor.white.setFill()
        NSRect(origin: .zero, size: size).fill()
        NSGraphicsContext.current?.imageInterpolation = .none
        let source = NSImage(cgImage: cgImage, size: NSSize(width: cgImage.width, height: cgImage.height))
        source.draw(
            in: NSRect(origin: .zero, size: size),
            from: NSRect(origin: .zero, size: source.size),
            operation: .sourceOver,
            fraction: 1
        )
        image.unlockFocus()
        return image
    }

    private func chooseRepositoryDirectory() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            selectedRepoPath = url.path
            store.repoPath = url.path
        }
    }
}
