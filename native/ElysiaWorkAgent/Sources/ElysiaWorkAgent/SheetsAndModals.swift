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
                Button("打开 CLI 终端") {
                    store.openTerminal(for: slot.slotId)
                    dismiss()
                }
                .buttonStyle(.bordered)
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

// MARK: - Settings

struct SettingsView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var selectedRepoPath = ""
    @State private var pairURL = ""
    @State private var showPairingQR = false

    var body: some View {
        Form {
            Section {
                HStack(spacing: 10) {
                    Image(systemName: "sparkles.rectangle.stack")
                        .font(.system(size: 26))
                        .foregroundStyle(StarryTheme.accent)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(AppInfo.versionBadge)
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(StarryTheme.accent)
                        Text(AppInfo.displayName)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(StarryTheme.textPrimary)
                    }
                }
            }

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
        .frame(width: 540, height: 560)
        .padding(18)
        .background(StarryTheme.bg)
        .onAppear {
            selectedRepoPath = store.repoPath
            let macIP = store.remoteInfo.macTailscaleIp.trimmingCharacters(in: .whitespacesAndNewlines)
            pairURL = macIP.isEmpty ? store.serverURLString : "http://\(macIP):\(store.port)"
            showPairingQR = false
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
