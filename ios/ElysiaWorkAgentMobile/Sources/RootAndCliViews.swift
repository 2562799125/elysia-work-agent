import SwiftUI
import UIKit

// MARK: - Shared mobile presentation helpers

@ViewBuilder
func mobilePill(
    _ title: String,
    color: Color = MobileTheme.textSecondary,
    fill: Color? = nil,
    icon: String? = nil
) -> some View {
    HStack(spacing: 5) {
        if let icon {
            Image(systemName: icon)
                .font(.caption2.weight(.bold))
        }
        Text(title)
            .font(.caption.weight(.semibold))
            .lineLimit(1)
    }
    .foregroundStyle(color)
    .padding(.horizontal, 9)
    .padding(.vertical, 5)
    .background((fill ?? color.opacity(0.12)), in: Capsule())
    .overlay(Capsule().stroke(color.opacity(0.2), lineWidth: 1))
}

func mobileStatusColor(_ value: String) -> Color {
    let normalized = value.lowercased()
    if normalized.contains("error") || normalized.contains("fail") || normalized.contains("offline") || normalized.contains("disconnected") || normalized.contains("拒绝") {
        return MobileTheme.rose
    }
    if normalized.contains("online") || normalized.contains("connected") || normalized.contains("idle") || normalized.contains("success") || normalized.contains("完成") {
        return MobileTheme.green
    }
    if normalized.contains("busy") || normalized.contains("working") || normalized.contains("connect") || normalized.contains("running") || normalized.contains("pending") || normalized.contains("进行") {
        return MobileTheme.amber
    }
    return MobileTheme.textSecondary
}

func mobileStatusFill(_ value: String) -> Color {
    mobileStatusColor(value).opacity(0.12)
}

struct MobileCard<Content: View>: View {
    private let content: Content

    init(@ViewBuilder content: () -> Content) {
        self.content = content()
    }

    var body: some View {
        content
            .padding(14)
            .background(MobileTheme.card, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .stroke(MobileTheme.border, lineWidth: 1)
            )
    }
}

private func dismissMobileKeyboard() {
    UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
}

// MARK: - Root navigation

struct RootView: View {
    @ObservedObject var store: MobileStore

    var body: some View {
        ZStack(alignment: .top) {
            TabView(selection: $store.selectedTab) {
                CliDirectView(store: store)
                    .tabItem { Label("CLI 直控", systemImage: "terminal") }
                    .tag(MobileTab.cliDirect)

                if store.approvals.count > 0 {
                    ReviewView(store: store)
                        .tabItem { Label("审查", systemImage: "checkmark.shield") }
                        .badge(store.approvals.count)
                        .tag(MobileTab.review)
                } else {
                    ReviewView(store: store)
                        .tabItem { Label("审查", systemImage: "checkmark.shield") }
                        .tag(MobileTab.review)
                }

                DuoMobileView(store: store)
                    .tabItem { Label("双端", systemImage: "arrow.left.arrow.right") }
                    .tag(MobileTab.duo)

                RemoteMobileView(store: store)
                    .tabItem { Label("远程", systemImage: "desktopcomputer") }
                    .tag(MobileTab.remote)
            }
            .tint(MobileTheme.accent)

            if let message = store.toastMessage {
                HStack(spacing: 8) {
                    Image(systemName: store.toastIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                    Text(message)
                        .font(.subheadline.weight(.medium))
                        .lineLimit(2)
                }
                .foregroundStyle(store.toastIsError ? MobileTheme.rose : MobileTheme.textPrimary)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().stroke(store.toastIsError ? MobileTheme.rose.opacity(0.35) : MobileTheme.borderStrong, lineWidth: 1))
                .padding(.horizontal, 18)
                .padding(.top, 8)
                .transition(.move(edge: .top).combined(with: .opacity))
                .animation(.easeInOut(duration: 0.2), value: store.toastMessage)
            }
        }
        .background(MobileTheme.bg.ignoresSafeArea())
        .sheet(isPresented: $store.showPairingSheet) {
            PairingSheet(store: store)
        }
        .sheet(isPresented: $store.showChatListSheet) {
            ChatListSheet(store: store)
        }
        .onChange(of: store.selectedTab) { _, _ in
            store.haptic()
        }
    }
}

// MARK: - CLI direct view

struct CliDirectView: View {
    @ObservedObject var store: MobileStore
    @State private var healthSlot: AgentSlot?
    @State private var chatDraft = ""
    @State private var terminalInput = ""
    @State private var terminalBackend = ""
    @State private var terminalSubdir = ""
    @State private var terminalWorktree = false
    @State private var terminalFontSize: CGFloat = 12
    @State private var terminalWrap = true
    @State private var showPermissionSheet = false
    @State private var showTurboConfirmation = false
    @State private var turboConfirmationChat: MasterChat?

    private var onlineSlots: [AgentSlot] {
        store.slots.filter(\.isOnline)
    }

    private var activeSlot: AgentSlot? {
        if let selected = store.slots.first(where: { $0.slotId == store.selectedSlotId }) {
            return selected
        }
        return onlineSlots.first ?? store.slots.first
    }

    private var activeChat: MasterChat? {
        store.selectedChat ?? store.chats.first
    }

    private var terminalOutput: String {
        guard let slot = activeSlot else { return "" }
        return store.ptyBuffers[slot.slotId] ?? ""
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    nodeStrip
                    Picker("模式", selection: $store.cliSubMode) {
                        ForEach(MobileCliSubMode.allCases) { mode in
                            Text(mode.title).tag(mode)
                        }
                    }
                    .pickerStyle(.segmented)
                    .onChange(of: store.cliSubMode) { _, _ in
                        store.haptic()
                    }

                    if store.connectionState == .unconfigured {
                        unpairedCard
                    }

                    if store.cliSubMode == .chat {
                        chatContent
                    } else {
                        terminalContent
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
            }
            .background(MobileTheme.bg)
            .scrollDismissesKeyboard(.interactively)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if store.cliSubMode == .terminal, let slot = activeSlot {
                    smartKeyBar(slot)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 8)
                        .background(.ultraThinMaterial)
                }
            }
            .navigationTitle("CLI 直控")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        store.showPairingSheet = true
                        store.haptic()
                    } label: {
                        HStack(spacing: 5) {
                            Circle()
                                .fill(mobileStatusColor(store.connectionState.rawValue))
                                .frame(width: 7, height: 7)
                            Text(store.connectionState.rawValue)
                                .font(.caption.weight(.semibold))
                        }
                        .foregroundStyle(MobileTheme.textPrimary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .background(MobileTheme.card, in: Capsule())
                        .overlay(Capsule().stroke(MobileTheme.border, lineWidth: 1))
                    }
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button("对话列表", systemImage: "list.bullet.rectangle") {
                        store.showChatListSheet = true
                        store.haptic()
                    }
                    Button {
                        Task { await store.refreshAll() }
                        store.haptic()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    Button {
                        store.showPairingSheet = true
                        store.haptic()
                    } label: {
                        Image(systemName: "gearshape")
                    }
                }
            }
        }
        .sheet(item: $healthSlot) { slot in
            NodeHealthSheet(store: store, slot: slot)
        }
        .sheet(isPresented: $showPermissionSheet) {
            if let chat = activeChat {
                permissionModeSheet(chat)
                    .presentationDetents([.medium])
                    .presentationDragIndicator(.visible)
            }
        }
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
        .onAppear {
            if store.selectedSlotId.isEmpty, let slot = onlineSlots.first ?? store.slots.first {
                store.selectedSlotId = slot.slotId
            }
            if store.selectedChat == nil, let chat = store.chats.first {
                store.selectChat(chat)
            }
            syncTerminalDefaults()
        }
        .onChange(of: store.selectedSlotId) { _, _ in
            syncTerminalDefaults()
            store.haptic()
        }
        .onChange(of: store.selectedChatId) { _, _ in
            syncTerminalDefaults()
        }
        .onChange(of: store.selectedWorkspace) { _, workspace in
            terminalSubdir = workspace
        }
    }

    private var nodeStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(onlineSlots) { slot in
                    HStack(spacing: 3) {
                        Button {
                            store.selectedSlotId = slot.slotId
                        } label: {
                            HStack(spacing: 7) {
                                Circle()
                                    .fill(mobileStatusColor(slot.status))
                                    .frame(width: 7, height: 7)
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack(spacing: 4) {
                                        Text(slot.label)
                                            .font(.caption.weight(.semibold))
                                        if slot.isDefaultPlanner {
                                            Text("默认")
                                                .font(.caption2.weight(.bold))
                                                .foregroundStyle(MobileTheme.accent)
                                        }
                                    }
                                    if slot.ptyActiveCount > 0 {
                                        Text("PTY ×\(slot.ptyActiveCount)")
                                            .font(.caption2)
                                            .foregroundStyle(MobileTheme.textMuted)
                                    }
                                }
                            }
                        }
                        .foregroundStyle(MobileTheme.textPrimary)
                        Button {
                            healthSlot = slot
                            store.haptic()
                        } label: {
                            Image(systemName: "info.circle")
                                .font(.caption)
                                .foregroundStyle(MobileTheme.textMuted)
                        }
                        .accessibilityLabel("查看节点健康")
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(store.selectedSlotId == slot.slotId ? MobileTheme.accentSoft : MobileTheme.card, in: Capsule())
                    .overlay(Capsule().stroke(store.selectedSlotId == slot.slotId ? MobileTheme.accent.opacity(0.45) : MobileTheme.border, lineWidth: 1))
                    .onLongPressGesture {
                        healthSlot = slot
                        store.haptic()
                    }
                }

                let offlineCount = store.slots.filter { !$0.isOnline }.count
                if offlineCount > 0 {
                    mobilePill("离线 / 待机 \(offlineCount)", color: MobileTheme.textMuted, icon: "pause.circle")
                }
                if onlineSlots.isEmpty && offlineCount == 0 {
                    mobilePill("等待节点", color: MobileTheme.textMuted, icon: "antenna.radiowaves.left.and.right")
                }
            }
        }
    }

    private var unpairedCard: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                Image(systemName: "qrcode.viewfinder")
                    .font(.system(size: 34, weight: .semibold))
                    .foregroundStyle(MobileTheme.accent)
                Text("连接工作台")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(MobileTheme.textPrimary)
                Text("扫描配对二维码，或手动填写 Tailscale 工作台地址。")
                    .font(.subheadline)
                    .foregroundStyle(MobileTheme.textSecondary)
                Button {
                    store.showPairingSheet = true
                    store.haptic(.medium)
                } label: {
                    Label("扫码配对 / 连接工作台", systemImage: "qrcode.viewfinder")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(MobileTheme.accent)
            }
        }
    }

    @ViewBuilder
    private var chatContent: some View {
        if let chat = activeChat {
            chatHeader(chat)
            chatMessages(chat)
            chatComposer(chat)
        } else {
            MobileCard {
                VStack(spacing: 12) {
                    Image(systemName: "bubble.left.and.bubble.right")
                        .font(.system(size: 32))
                        .foregroundStyle(MobileTheme.accent)
                    Text("还没有对话")
                        .font(.headline)
                    Text("选择一个 CLI 快速开始")
                        .font(.subheadline)
                        .foregroundStyle(MobileTheme.textSecondary)
                    quickStartButtons
                }
                .frame(maxWidth: .infinity)
            }
        }
    }

    private func chatHeader(_ chat: MasterChat) -> some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(chat.title)
                            .font(.headline)
                            .foregroundStyle(MobileTheme.textPrimary)
                        Text(chat.messageCount == 0 ? "准备开始" : "\(chat.messageCount) 条消息")
                            .font(.caption)
                            .foregroundStyle(MobileTheme.textMuted)
                    }
                    Spacer()
                    mobilePill(chat.brainLabel, color: MobileTheme.accent, fill: MobileTheme.accentSoft, icon: "brain.head.profile")
                }
                HStack(spacing: 8) {
                    mobilePill("📁 \(workspaceLabel(store.selectedWorkspace.isEmpty ? chat.workspacePath : store.selectedWorkspace))", color: MobileTheme.textSecondary, icon: "folder")
                    Menu {
                        Button("工作区根目录") {
                            store.selectedWorkspace = ""
                            store.haptic()
                        }
                        ForEach(store.workspaces) { workspace in
                            Button(workspace.name) {
                                store.selectedWorkspace = workspace.path
                                Task { await store.bindChatWorkspace(chat, path: workspace.path) }
                                store.haptic()
                            }
                        }
                    } label: {
                        Label("切换工作区", systemImage: "arrow.triangle.2.circlepath")
                            .font(.caption.weight(.semibold))
                    }
                    .foregroundStyle(MobileTheme.accent)
                }
            }
        }
    }

    private func chatMessages(_ chat: MasterChat) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(spacing: 10) {
                    if chat.messages.isEmpty {
                        quickStartButtons
                            .padding(.top, 16)
                    }
                    ForEach(chat.messages) { message in
                        HStack {
                            if message.role.lowercased() == "user" {
                                Spacer(minLength: 36)
                                Text(message.content)
                                    .font(.body)
                                    .foregroundStyle(.white)
                                    .textSelection(.enabled)
                                    .padding(12)
                                    .background(MobileTheme.accent, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                            } else {
                                VStack(alignment: .leading, spacing: 5) {
                                    if !message.brain.isEmpty {
                                        Text(message.brain)
                                            .font(.caption2.weight(.semibold))
                                            .foregroundStyle(MobileTheme.accent)
                                    }
                                    Text(message.content)
                                        .font(.body)
                                        .foregroundStyle(MobileTheme.textPrimary)
                                        .textSelection(.enabled)
                                }
                                .padding(12)
                                .background(MobileTheme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(MobileTheme.border, lineWidth: 1))
                                Spacer(minLength: 36)
                            }
                        }
                        .id(message.id)
                    }
                    if store.thinkingChatIds.contains(chat.id) {
                        HStack {
                            HStack(spacing: 7) {
                                ProgressView()
                                    .controlSize(.small)
                                Text("思考中…")
                                    .font(.subheadline)
                                    .foregroundStyle(MobileTheme.textSecondary)
                            }
                            .padding(12)
                            .background(MobileTheme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(MobileTheme.border, lineWidth: 1))
                            Spacer()
                        }
                        .id("thinking-\(chat.id)")
                    }
                }
                .padding(.vertical, 2)
            }
            .frame(minHeight: 160)
            .scrollDismissesKeyboard(.interactively)
            .onAppear {
                if let last = chat.messages.last {
                    proxy.scrollTo(last.id, anchor: .bottom)
                }
            }
            .onChange(of: chat.messages.count) { _, _ in
                if let last = chat.messages.last {
                    withAnimation(.easeOut(duration: 0.2)) {
                        proxy.scrollTo(last.id, anchor: .bottom)
                    }
                }
            }
        }
    }

    private func chatComposer(_ chat: MasterChat) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            permissionModeButton(chat)

            TextField("输入消息…", text: $chatDraft, axis: .vertical)
                .lineLimit(1...4)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(MobileTheme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(MobileTheme.border, lineWidth: 1))
            Button {
                let message = chatDraft
                chatDraft = ""
                dismissMobileKeyboard()
                store.haptic(.medium)
                Task {
                    await store.sendChatMessage(chatId: chat.id, content: message, subdir: store.selectedWorkspace)
                }
            } label: {
                Image(systemName: "arrow.up")
                    .font(.headline.weight(.bold))
                    .foregroundStyle(.white)
                    .frame(width: 42, height: 42)
                    .background(MobileTheme.accent, in: Circle())
            }
            .disabled(chatDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            .accessibilityLabel("发送")
        }
        .overlay(alignment: .topTrailing) {
            Button {
                dismissMobileKeyboard()
            } label: {
                Image(systemName: "keyboard.chevron.compact.down")
                    .font(.caption)
                    .foregroundStyle(MobileTheme.textMuted)
                    .padding(6)
            }
            .offset(x: -48, y: -28)
        }
    }

    private func permissionModeButton(_ chat: MasterChat) -> some View {
        let mode = chat.permissionModeEnum
        let color = permissionModeColor(mode)
        let fill = permissionModeFill(mode)

        return Button {
            dismissMobileKeyboard()
            showPermissionSheet = true
        } label: {
            HStack(spacing: 5) {
                Image(systemName: mode.icon)
                    .font(.caption2.weight(.bold))
                Text(mode.title)
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
            }
            .foregroundStyle(color)
            .padding(.horizontal, 9)
            .frame(height: 42)
            .background(fill, in: Capsule())
            .overlay(Capsule().stroke(color.opacity(0.3), lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("权限模式：\(mode.title)")
    }

    private func permissionModeSheet(_ chat: MasterChat) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 7) {
                Text("此对话")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(MobileTheme.textPrimary)
                Image(systemName: "info.circle")
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(MobileTheme.textMuted)
                Spacer(minLength: 0)
            }

            Text("权限模式仅对当前对话生效，不会修改全局设置。")
                .font(.caption)
                .foregroundStyle(MobileTheme.textMuted)

            VStack(spacing: 5) {
                ForEach(ChatPermissionMode.allCases) { mode in
                    permissionModeRow(chat: chat, mode: mode)
                }
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(MobileTheme.bg)
    }

    private func permissionModeRow(chat: MasterChat, mode: ChatPermissionMode) -> some View {
        let isActive = chat.permissionModeEnum == mode
        let color = permissionModeColor(mode)

        return Button {
            showPermissionSheet = false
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
                    .font(.body.weight(.semibold))
                    .foregroundStyle(color)
                    .frame(width: 22, height: 22)

                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(mode.title)
                            .font(.subheadline.weight(.bold))
                            .foregroundStyle(MobileTheme.textPrimary)
                        if mode == .turbo {
                            Text("高风险")
                                .font(.caption2.weight(.bold))
                                .foregroundStyle(MobileTheme.rose)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(MobileTheme.roseSoft, in: Capsule())
                        }
                    }
                    Text(mode.subtitle)
                        .font(.caption)
                        .foregroundStyle(MobileTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                if isActive {
                    Image(systemName: "checkmark")
                        .font(.subheadline.weight(.bold))
                        .foregroundStyle(MobileTheme.accent)
                        .padding(.top, 2)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(isActive ? MobileTheme.accentSoft.opacity(0.65) : MobileTheme.card, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(isActive ? MobileTheme.accent.opacity(0.35) : MobileTheme.border, lineWidth: 1))
        }
        .buttonStyle(.plain)
    }

    private func permissionModeColor(_ mode: ChatPermissionMode) -> Color {
        mode == .turbo ? MobileTheme.rose : MobileTheme.accent
    }

    private func permissionModeFill(_ mode: ChatPermissionMode) -> Color {
        mode == .turbo ? MobileTheme.roseSoft : MobileTheme.accentSoft
    }

    private var quickStartButtons: some View {
        VStack(spacing: 8) {
            quickStartButton("Antigravity CLI (agy)", brain: "agy", icon: "sparkles")
            quickStartButton("Codex CLI", brain: "codex", icon: "chevron.left.forwardslash.chevron.right")
            quickStartButton("Gemini CLI", brain: "gemini", icon: "diamond.circle")
        }
        .frame(maxWidth: .infinity)
    }

    private func quickStartButton(_ title: String, brain: String, icon: String) -> some View {
        Button {
            store.haptic(.medium)
            Task { _ = await store.createChat(brain: brain) }
        } label: {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
                .lineLimit(1)
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity, minHeight: 40)
        }
        .buttonStyle(.bordered)
        .tint(MobileTheme.accent)
    }

    @ViewBuilder
    private var terminalContent: some View {
        if let slot = activeSlot {
            terminalControls(slot)
            terminalScrollView(slot)
            terminalComposer(slot)
        } else {
            MobileCard {
                VStack(spacing: 8) {
                    Image(systemName: "terminal")
                        .font(.system(size: 32))
                        .foregroundStyle(MobileTheme.accent)
                    Text("请选择一个在线节点")
                        .font(.headline)
                    Text("节点上线后即可打开 PTY 终端。")
                        .font(.subheadline)
                        .foregroundStyle(MobileTheme.textSecondary)
                }
                .frame(maxWidth: .infinity)
            }
        }
    }

    private func terminalControls(_ slot: AgentSlot) -> some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Menu {
                        Picker("backend", selection: $terminalBackend) {
                            ForEach(backendChoices(slot), id: \.self) { backend in
                                Text(backend.isEmpty ? "默认 backend" : backend).tag(backend)
                            }
                        }
                    } label: {
                        Label(terminalBackend.isEmpty ? "backend" : terminalBackend, systemImage: "cpu")
                            .font(.subheadline.weight(.semibold))
                    }
                    .foregroundStyle(MobileTheme.accent)
                    Spacer()
                    Menu {
                        Button("工作区根目录") { terminalSubdir = "" }
                        ForEach(store.workspaces) { workspace in
                            Button(workspace.name) { terminalSubdir = workspace.path }
                        }
                    } label: {
                        mobilePill("📁 \(workspaceLabel(terminalSubdir.isEmpty ? store.selectedWorkspace : terminalSubdir))", color: MobileTheme.textSecondary, icon: "folder")
                    }
                }
                HStack(spacing: 8) {
                    Toggle("Worktree", isOn: $terminalWorktree)
                        .toggleStyle(.switch)
                        .font(.caption.weight(.semibold))
                    Spacer()
                    Button("启动", systemImage: "play.fill") {
                        store.haptic(.medium)
                        Task { await store.startPty(slotId: slot.slotId, backend: terminalBackend, subdir: terminalSubdir.isEmpty ? store.selectedWorkspace : terminalSubdir, useWorktree: terminalWorktree) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.green)
                    Button("停止", systemImage: "stop.fill") {
                        store.haptic()
                        Task { await store.stopPty(slotId: slot.slotId) }
                    }
                    .buttonStyle(.bordered)
                    Button("清空", systemImage: "trash") {
                        store.ptyBuffers[slot.slotId] = ""
                        store.haptic()
                    }
                    .buttonStyle(.bordered)
                }
                HStack(spacing: 8) {
                    Button("A-") {
                        terminalFontSize = max(10, terminalFontSize - 1)
                        store.haptic()
                    }
                    Button("A+") {
                        terminalFontSize = min(16, terminalFontSize + 1)
                        store.haptic()
                    }
                    Toggle("横向滚动", isOn: Binding(get: { !terminalWrap }, set: { terminalWrap = !$0 }))
                        .font(.caption)
                        .toggleStyle(.switch)
                }
                .buttonStyle(.bordered)
            }
        }
    }

    private func terminalScrollView(_ slot: AgentSlot) -> some View {
        ScrollViewReader { proxy in
            ScrollView(terminalWrap ? [.vertical, .horizontal] : [.vertical], showsIndicators: true) {
                Text(terminalOutput.isEmpty ? "等待终端输出…" : terminalOutput)
                    .font(.system(size: terminalFontSize, design: .monospaced))
                    .foregroundStyle(MobileTheme.terminalText)
                    .textSelection(.enabled)
                    .frame(maxWidth: terminalWrap ? .infinity : nil, alignment: .leading)
                    .fixedSize(horizontal: !terminalWrap, vertical: false)
                    .padding(14)
                    .id("pty-bottom")
            }
            .frame(minHeight: 260, maxHeight: 420)
            .background(MobileTheme.terminalBg, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .onAppear { proxy.scrollTo("pty-bottom", anchor: .bottom) }
            .onChange(of: terminalOutput) { _, _ in
                withAnimation(.easeOut(duration: 0.15)) {
                    proxy.scrollTo("pty-bottom", anchor: .bottom)
                }
            }
        }
    }

    private func smartKeyBar(_ slot: AgentSlot) -> some View {
        let keys = [("Enter", "\n"), ("Tab", "\t"), ("Esc", "\u{1B}"), ("y", "y"), ("n", "n"), ("↑", "\u{1B}[A"), ("↓", "\u{1B}[B"), ("Ctrl+C", "\u{03}")]
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(Array(keys.enumerated()), id: \.offset) { _, key in
                    Button(key.0) {
                        store.haptic()
                        Task { await store.sendPtyInput(slotId: slot.slotId, data: key.1, appendNewline: false) }
                    }
                    .font(.caption.weight(.bold))
                    .foregroundStyle(MobileTheme.terminalText)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(MobileTheme.terminalBg, in: Capsule())
                    .overlay(Capsule().stroke(MobileTheme.terminalGold.opacity(0.55), lineWidth: 1))
                }
            }
        }
    }

    private func terminalComposer(_ slot: AgentSlot) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("输入终端命令…", text: $terminalInput, axis: .vertical)
                .lineLimit(1...3)
                .textFieldStyle(.plain)
                .font(.system(.body, design: .monospaced))
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(MobileTheme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(MobileTheme.border, lineWidth: 1))
            Button {
                let command = terminalInput
                terminalInput = ""
                dismissMobileKeyboard()
                store.haptic(.medium)
                Task { await store.sendPtyInput(slotId: slot.slotId, data: command, appendNewline: true) }
            } label: {
                Image(systemName: "arrow.up")
                    .font(.headline.weight(.bold))
                    .foregroundStyle(.white)
                    .frame(width: 42, height: 42)
                    .background(MobileTheme.accent, in: Circle())
            }
            .disabled(terminalInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .overlay(alignment: .topTrailing) {
            Button {
                dismissMobileKeyboard()
            } label: {
                Image(systemName: "keyboard.chevron.compact.down")
                    .font(.caption)
                    .foregroundStyle(MobileTheme.textMuted)
                    .padding(6)
            }
            .offset(x: -48, y: -28)
        }
    }

    private func backendChoices(_ slot: AgentSlot) -> [String] {
        var choices = slot.availableBackends.map(\.id)
        if !slot.backend.isEmpty && !choices.contains(slot.backend) {
            choices.insert(slot.backend, at: 0)
        }
        if !slot.defaultBackend.isEmpty && !choices.contains(slot.defaultBackend) {
            choices.insert(slot.defaultBackend, at: 0)
        }
        if choices.isEmpty {
            choices = [""]
        }
        return choices
    }

    private func syncTerminalDefaults() {
        guard let slot = activeSlot else { return }
        if terminalBackend.isEmpty || !backendChoices(slot).contains(terminalBackend) {
            terminalBackend = slot.backend.isEmpty ? slot.defaultBackend : slot.backend
        }
        if terminalSubdir.isEmpty {
            terminalSubdir = store.selectedWorkspace.isEmpty ? (store.selectedChat?.workspacePath ?? slot.workspace) : store.selectedWorkspace
        }
    }
}
