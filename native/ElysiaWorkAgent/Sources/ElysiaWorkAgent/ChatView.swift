import SwiftUI

struct ChatView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var draft = ""
    @State private var newBrain = "agy"
    @State private var messageListChatID: String?
    @State private var messageListCount = 0
    @State private var showPermissionPopover = false
    @State private var showTurboConfirmation = false
    @State private var turboConfirmationChat: MasterChat?
    @State private var hoveredPermissionMode: ChatPermissionMode?

    var body: some View {
        HSplitView {
            chatRail
                .frame(minWidth: 232, idealWidth: 252, maxWidth: 300)

            chatPane
                .frame(minWidth: 560)
        }
        .background(StarryTheme.bg)
        .alert("确认开启「极速」模式？", isPresented: $showTurboConfirmation) {
            Button("取消", role: .cancel) {
                turboConfirmationChat = nil
            }
            Button("确认开启", role: .destructive) {
                guard let chat = turboConfirmationChat else {
                    return
                }
                turboConfirmationChat = nil
                Task {
                    await store.updateChatPermissionMode(chat, mode: .turbo)
                }
            }
        } message: {
            Text("本对话将无限制自动放行所有命令（agy 使用 --dangerously-skip-permissions，codex 跳过沙箱审批）。请仅在完全可信的任务下开启。")
        }
    }

    // MARK: - Chat rail

    private var chatRail: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Button {
                    Task {
                        _ = await store.createChat(
                            brain: newBrain,
                            title: "新对话",
                            workspacePath: store.selectedWorkspace.isEmpty ? nil : store.selectedWorkspace
                        )
                    }
                } label: {
                    Label("新对话", systemImage: "plus")
                        .font(.system(size: 12, weight: .semibold))
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)

                Menu {
                    brainMenuButton("agy", title: "Antigravity CLI (agy)")
                    brainMenuButton("codex", title: "Codex CLI")
                    brainMenuButton("gemini", title: "Gemini CLI")
                } label: {
                    Image(systemName: "brain.head.profile")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .frame(width: 30, height: 28)
                        .background(StarryTheme.card)
                        .overlay(RoundedRectangle(cornerRadius: 7).stroke(StarryTheme.border))
                        .clipShape(RoundedRectangle(cornerRadius: 7))
                }
                .menuStyle(.borderlessButton)
                .help("当前脑")
            }
            .padding(12)

            Divider()
                .overlay(StarryTheme.border)

            ScrollView {
                LazyVStack(spacing: 5) {
                    ForEach(store.chats) { chat in
                        chatRailRow(chat)
                    }
                }
                .padding(8)
            }
        }
        .background(StarryTheme.sidebarBg)
        .overlay(alignment: .trailing) {
            Rectangle()
                .fill(StarryTheme.border)
                .frame(width: 1)
        }
    }

    private func brainMenuButton(_ brain: String, title: String) -> some View {
        Button {
            newBrain = brain
        } label: {
            HStack {
                Text(title)
                if newBrain == brain {
                    Spacer()
                    Image(systemName: "checkmark")
                }
            }
        }
    }

    private func chatRailRow(_ chat: MasterChat) -> some View {
        Button {
            store.selectChat(chat)
        } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text(chat.title.isEmpty ? "新对话" : chat.title)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                        .lineLimit(1)
                    Spacer(minLength: 0)
                    Text("\(chat.messageCount)")
                        .font(.system(size: 10))
                        .foregroundStyle(StarryTheme.textMuted)
                }

                HStack(spacing: 5) {
                    Text(chat.brainLabel)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(StarryTheme.accent)
                        .lineLimit(1)
                    Spacer(minLength: 0)
                    Text(formatEpoch(chat.updatedAt ?? chat.createdAt))
                        .font(.system(size: 9))
                        .foregroundStyle(StarryTheme.textMuted)
                }

                if !chat.workspacePath.isEmpty {
                    Text("📁 \(workspaceLabel(chat.workspacePath))")
                        .font(.system(size: 9, weight: .medium))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .background(StarryTheme.card)
                        .clipShape(Capsule())
                }
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(store.selectedChatId == chat.id ? StarryTheme.accentSoft : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .contextMenu {
            Button("绑定 / 切换工作区…") {
                store.workspaceModalChat = chat
            }
            Button("引入新文件夹…") {
                Task {
                    await store.pickLocalFolder(bindChat: chat)
                }
            }
            Button("重命名…") {
                store.renameChatTarget = chat
            }
            Divider()
            Button("删除", role: .destructive) {
                Task {
                    await store.deleteChat(chat)
                }
            }
        }
    }

    // MARK: - Main pane

    @ViewBuilder
    private var chatPane: some View {
        VStack(spacing: 0) {
            cliModeStrip
            Divider()
                .overlay(StarryTheme.border)

            Group {
                switch store.cliSubMode {
                case .chat:
                    chatWorkspace
                case .terminal:
                    PtyTerminalView(store: store)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(StarryTheme.bg)
    }

    private var cliModeStrip: some View {
        HStack(spacing: 10) {
            Label("CLI 直控", systemImage: WorkbenchTab.cliDirect.icon)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(StarryTheme.textSecondary)

            Spacer(minLength: 8)

            if store.cliSubMode == .terminal, !activeWorkspacePath.isEmpty {
                HStack(spacing: 5) {
                    Image(systemName: "folder.fill")
                    Text(workspaceLabel(activeWorkspacePath))
                        .lineLimit(1)
                }
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(StarryTheme.textSecondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 5)
                .background(StarryTheme.sidebarBg)
                .clipShape(Capsule())
            }

            Picker("模式", selection: $store.cliSubMode) {
                ForEach(CliSubMode.allCases) { mode in
                    Label(mode.title, systemImage: mode.icon)
                        .tag(mode)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 168)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(StarryTheme.card)
    }

    @ViewBuilder
    private var chatWorkspace: some View {
        if let chat = store.selectedChat {
            VStack(spacing: 0) {
                chatToolbar(chat)
                Divider()
                    .overlay(StarryTheme.border)
                messageList(chat)
                composer(chat)
            }
        } else {
            emptyChatState
        }
    }

    private var activeWorkspacePath: String {
        if !store.selectedWorkspace.isEmpty {
            return store.selectedWorkspace
        }
        return store.selectedChat?.workspacePath ?? ""
    }

    private func chatToolbar(_ chat: MasterChat) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(chat.title.isEmpty ? "新对话" : chat.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .lineLimit(1)
                HStack(spacing: 7) {
                    Text(chat.brainLabel)
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.accent)
                    if chat.permissionModeEnum == .turbo {
                        Text("⚠ 极速")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(StarryTheme.rose)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 3)
                            .background(StarryTheme.roseSoft)
                            .clipShape(Capsule())
                    }
                }
            }

            Spacer(minLength: 10)

            workspacePicker(chat)
                .frame(maxWidth: 250)

            Button {
                Task {
                    await store.pickLocalFolder(bindChat: chat)
                }
            } label: {
                Label("引入", systemImage: "folder.badge.plus")
                    .font(.system(size: 11, weight: .medium))
            }
            .buttonStyle(.bordered)

            Menu {
                Button("重命名…") {
                    store.renameChatTarget = chat
                }
                Button("绑定 / 切换工作区…") {
                    store.workspaceModalChat = chat
                }
                Button("引入新文件夹…") {
                    Task {
                        await store.pickLocalFolder(bindChat: chat)
                    }
                }
                Divider()
                Button("删除", role: .destructive) {
                    Task {
                        await store.deleteChat(chat)
                    }
                }
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 12, weight: .semibold))
                    .frame(width: 28, height: 28)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 7).stroke(StarryTheme.border))
                    .clipShape(RoundedRectangle(cornerRadius: 7))
            }
            .menuStyle(.borderlessButton)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(StarryTheme.card)
    }

    private func workspacePicker(_ chat: MasterChat) -> some View {
        let selection = Binding<String>(
            get: { chat.workspacePath },
            set: { path in
                Task {
                    await store.bindChatWorkspace(chat, path: path)
                }
            }
        )

        return Picker("工作区", selection: selection) {
            Text("工作区根目录")
                .tag("")
            if !store.workspaces.isEmpty {
                Section("已引入本地工作区") {
                    ForEach(store.workspaces) { workspace in
                        Text(workspace.name)
                            .tag(workspace.path)
                    }
                }
            }
            if !store.desktopDirs.isEmpty {
                Section("桌面项目目录") {
                    ForEach(store.desktopDirs) { directory in
                        Text(directory.name)
                            .tag(directory.path)
                    }
                }
            }
        }
        .pickerStyle(.menu)
        .controlSize(.small)
    }

    private var emptyChatState: some View {
        VStack(spacing: 18) {
            Image(systemName: "bubble.left.and.bubble.right")
                .font(.system(size: 38, weight: .light))
                .foregroundStyle(StarryTheme.accent)
            VStack(spacing: 6) {
                Text("从一个新对话开始")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Text("选择一个 CLI 脑，或者先引入一个本地工作区。")
                    .font(.system(size: 12))
                    .foregroundStyle(StarryTheme.textSecondary)
            }
            HStack(spacing: 8) {
                quickStartButton("Antigravity CLI (agy)", brain: "agy")
                quickStartButton("Codex CLI", brain: "codex")
                quickStartButton("Gemini CLI", brain: "gemini")
            }
            Button {
                Task {
                    await store.pickLocalFolder()
                }
            } label: {
                Label("引入本地文件夹…", systemImage: "folder.badge.plus")
            }
            .buttonStyle(.bordered)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(StarryTheme.bg)
    }

    private func quickStartButton(_ title: String, brain: String) -> some View {
        Button {
            Task {
                _ = await store.createChat(
                    brain: brain,
                    title: "新对话",
                    workspacePath: store.selectedWorkspace.isEmpty ? nil : store.selectedWorkspace
                )
            }
        } label: {
            Text(title)
                .font(.system(size: 11, weight: .medium))
        }
        .buttonStyle(.bordered)
    }

    private func messageList(_ chat: MasterChat) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(chat.messages) { message in
                        messageBubble(message)
                            .id(message.id)
                    }

                    if store.thinkingChatIds.contains(chat.id) {
                        thinkingCard
                            .id("thinking-\(chat.id)")
                    }

                    Color.clear
                        .frame(height: 1)
                        .id("bottom")
                }
                .padding(20)
            }
            .scrollContentBackground(.hidden)
            .onAppear {
                messageListChatID = chat.id
                messageListCount = chat.messages.count
                proxy.scrollTo("bottom", anchor: .bottom)
            }
            .onChange(of: chat.id) { _, _ in
                messageListChatID = chat.id
                messageListCount = chat.messages.count
                proxy.scrollTo("bottom", anchor: .bottom)
            }
            .onChange(of: chat.messages.count) { oldCount, newCount in
                guard messageListChatID == chat.id, messageListCount == oldCount, newCount > oldCount else {
                    messageListChatID = chat.id
                    messageListCount = newCount
                    return
                }
                messageListCount = newCount
                withAnimation(.easeOut(duration: 0.12)) {
                    proxy.scrollTo("bottom", anchor: .bottom)
                }
            }
            .onChange(of: store.thinkingChatIds.contains(chat.id)) { _, _ in
                proxy.scrollTo("bottom", anchor: .bottom)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func messageBubble(_ message: ChatMessage) -> some View {
        let isUser = message.role.lowercased() == "user"
        return HStack {
            if isUser {
                Spacer(minLength: 80)
            }
            VStack(alignment: isUser ? .trailing : .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Text(message.role.isEmpty ? "assistant" : message.role)
                    Text(formatEpoch(message.createdAt))
                }
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(StarryTheme.textMuted)

                Text(message.content)
                    .font(.system(size: 13))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .textSelection(.enabled)
                    .padding(.horizontal, 13)
                    .padding(.vertical, 10)
                    .background(isUser ? StarryTheme.accentSoft : StarryTheme.card)
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(isUser ? StarryTheme.accent.opacity(0.2) : StarryTheme.border)
                    )
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            if !isUser {
                Spacer(minLength: 80)
            }
        }
        .frame(maxWidth: .infinity, alignment: isUser ? .trailing : .leading)
    }

    private var thinkingCard: some View {
        HStack(spacing: 9) {
            ProgressView()
                .controlSize(.small)
            Text("正在等待 CLI 回复…")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(StarryTheme.textSecondary)
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 10)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
    }

    private func composer(_ chat: MasterChat) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if !chat.workspacePath.isEmpty {
                HStack(spacing: 5) {
                    Image(systemName: "folder.fill")
                    Text("工作区 · \(workspaceLabel(chat.workspacePath))")
                }
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(StarryTheme.textSecondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(StarryTheme.sidebarBg)
                .clipShape(Capsule())
            }

            HStack(alignment: .bottom, spacing: 10) {
                permissionModeButton(chat)

                TextField("输入消息，按回车发送…", text: $draft, axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.plain)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.borderStrong))
                    .onSubmit {
                        send(chat)
                    }

                Button {
                    send(chat)
                } label: {
                    Text("发送")
                        .font(.system(size: 12, weight: .semibold))
                        .frame(width: 54, height: 36)
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
                .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(14)
        .background(StarryTheme.card)
        .overlay(alignment: .top) {
            Rectangle()
                .fill(StarryTheme.border)
                .frame(height: 1)
        }
    }

    private func permissionModeButton(_ chat: MasterChat) -> some View {
        let mode = chat.permissionModeEnum
        let color = permissionModeColor(mode)
        let fill = permissionModeFill(mode)

        return Button {
            showPermissionPopover = true
        } label: {
            HStack(spacing: 5) {
                Image(systemName: mode.icon)
                    .font(.system(size: 11, weight: .semibold))
                Text(mode.title)
                    .font(.system(size: 11, weight: .semibold))
            }
            .foregroundStyle(color)
            .padding(.horizontal, 9)
            .frame(height: 36)
            .background(fill)
            .overlay(Capsule().stroke(color.opacity(0.3)))
            .clipShape(Capsule())
        }
        .buttonStyle(.plain)
        .help("切换此对话的权限模式")
        .popover(isPresented: $showPermissionPopover, arrowEdge: .top) {
            permissionModePopover(chat)
        }
    }

    private func permissionModePopover(_ chat: MasterChat) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 6) {
                Text("此对话")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Image(systemName: "info.circle")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(StarryTheme.textMuted)
                    .help("权限模式仅对当前对话生效，不会修改全局设置。")
                Spacer(minLength: 0)
            }

            Text("权限模式仅对当前对话生效，不会修改全局设置。")
                .font(.system(size: 10))
                .foregroundStyle(StarryTheme.textMuted)

            VStack(spacing: 4) {
                ForEach(ChatPermissionMode.allCases) { mode in
                    permissionModeRow(chat: chat, mode: mode)
                }
            }
        }
        .padding(12)
        .frame(width: 380)
        .background(StarryTheme.card)
    }

    private func permissionModeRow(chat: MasterChat, mode: ChatPermissionMode) -> some View {
        let isActive = chat.permissionModeEnum == mode
        let color = permissionModeColor(mode)

        return Button {
            showPermissionPopover = false
            if mode == .turbo {
                guard !isActive else {
                    return
                }
                turboConfirmationChat = chat
                showTurboConfirmation = true
            } else if !isActive {
                Task {
                    await store.updateChatPermissionMode(chat, mode: mode)
                }
            }
        } label: {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: mode.icon)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(color)
                    .frame(width: 20, height: 20)

                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(mode.title)
                            .font(.system(size: 12, weight: .bold))
                            .foregroundStyle(StarryTheme.textPrimary)
                        if mode == .turbo {
                            Text("高风险")
                                .font(.system(size: 9, weight: .bold))
                                .foregroundStyle(StarryTheme.rose)
                                .padding(.horizontal, 5)
                                .padding(.vertical, 2)
                                .background(StarryTheme.roseSoft)
                                .clipShape(Capsule())
                        }
                    }
                    Text(mode.subtitle)
                        .font(.system(size: 10))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                if isActive {
                    Image(systemName: "checkmark")
                        .font(.system(size: 12, weight: .bold))
                        .foregroundStyle(StarryTheme.accent)
                        .padding(.top, 2)
                }
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(hoveredPermissionMode == mode ? StarryTheme.accentSoft.opacity(0.7) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focusEffectDisabled()
        .onHover { isHovering in
            hoveredPermissionMode = isHovering ? mode : nil
        }
    }

    private func permissionModeColor(_ mode: ChatPermissionMode) -> Color {
        mode == .turbo ? StarryTheme.rose : StarryTheme.accent
    }

    private func permissionModeFill(_ mode: ChatPermissionMode) -> Color {
        mode == .turbo ? StarryTheme.roseSoft : StarryTheme.accentSoft
    }

    private func send(_ chat: MasterChat) {
        let content = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty else {
            return
        }
        draft = ""
        Task {
            await store.sendChatMessage(
                chatId: chat.id,
                content: content,
                subdir: chat.workspacePath
            )
        }
    }
}
