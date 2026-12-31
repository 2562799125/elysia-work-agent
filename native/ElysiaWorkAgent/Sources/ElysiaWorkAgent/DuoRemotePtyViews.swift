import SwiftUI

// MARK: - Duo view

struct DuoView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var draft = ""

    var body: some View {
        HSplitView {
            initiatorColumn
                .frame(minWidth: 230, idealWidth: 260)
            timelineColumn
                .frame(minWidth: 390, idealWidth: 540)
            targetsColumn
                .frame(minWidth: 260, idealWidth: 320)
        }
        .padding(14)
        .background(StarryTheme.bg)
    }

    private var initiatorColumn: some View {
        VStack(alignment: .leading, spacing: 12) {
            columnTitle("发起端", icon: "arrow.up.right.circle")

            Picker("源端", selection: $store.duoSourceId) {
                Text("选择源端")
                    .tag("")
                ForEach(store.onlineSlots) { slot in
                    Text("● \(slot.label)")
                        .tag(slot.slotId)
                }
                ForEach(store.slots.filter { !$0.isOnline }) { slot in
                    Text("○ \(slot.label)")
                        .tag(slot.slotId)
                }
            }
            .pickerStyle(.menu)
            .labelsHidden()
            .frame(maxWidth: .infinity, alignment: .leading)

            if let source = store.slot(for: store.duoSourceId) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(duoSlotColor(source))
                            .frame(width: 8, height: 8)
                        Text(source.statusChinese)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(duoSlotColor(source))
                    }
                    Text(source.hostName.isEmpty ? source.slotId : source.hostName)
                        .font(.system(size: 11))
                        .foregroundStyle(StarryTheme.textSecondary)
                    if !source.backend.isEmpty {
                        duoPill(source.backend, color: StarryTheme.accent)
                    }
                    if !slotPrimaryApp(source).isEmpty {
                        Button {
                            Task {
                                await store.openLocalApp(slotPrimaryApp(source))
                            }
                        } label: {
                            Label("打开软件", systemImage: "macwindow")
                                .font(.system(size: 11, weight: .medium))
                        }
                        .buttonStyle(.bordered)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(StarryTheme.card)
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
            } else {
                Text("选择发起端桌面端后，可查看其状态/日志，并通过 MCP 或节点通道协同派发给右侧执行端集合。")
                    .font(.system(size: 11))
                    .foregroundStyle(StarryTheme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Button {
                Task {
                    await store.refreshAll()
                }
            } label: {
                Label("刷新", systemImage: "arrow.clockwise")
                    .font(.system(size: 11, weight: .medium))
            }
            .buttonStyle(.bordered)

            Text("最近日志")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(StarryTheme.textSecondary)
                .padding(.top, 4)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 5) {
                    if let source = store.slot(for: store.duoSourceId), !source.logs.isEmpty {
                        ForEach(Array(source.logs.suffix(12).reversed()), id: \.self) { line in
                            Text(line)
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(StarryTheme.textSecondary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    } else {
                        Text("暂无日志")
                            .font(.system(size: 10))
                            .foregroundStyle(StarryTheme.textMuted)
                    }
                }
            }
            .frame(maxHeight: .infinity)
        }
        .padding(14)
        .background(StarryTheme.card.opacity(0.65))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private var timelineColumn: some View {
        VStack(alignment: .leading, spacing: 10) {
            columnTitle("时间线与派发", icon: "point.3.connected.trianglepath.dotted")

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        if store.duoEvents.isEmpty {
                            Text("消息流会显示在这里。")
                                .font(.system(size: 11))
                                .foregroundStyle(StarryTheme.textMuted)
                                .padding(.top, 8)
                        } else {
                            ForEach(store.duoEvents) { event in
                                duoEventRow(event)
                                    .id(event.id)
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
                .onChange(of: store.duoEvents.count) { _, _ in
                    if let lastID = store.duoEvents.last?.id {
                        withAnimation(.easeOut(duration: 0.2)) {
                            proxy.scrollTo(lastID, anchor: .bottom)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            VStack(spacing: 9) {
                TextField("输入要转发或派发的消息…", text: $draft, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.plain)
                    .padding(.horizontal, 11)
                    .padding(.vertical, 9)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.borderStrong))
                    .onSubmit {
                        sendToSource()
                    }

                HStack(spacing: 8) {
                    Button("发送给源端") {
                        sendToSource()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.accent)
                    .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    Button("派发给执行端集合 (\(store.duoTargetIds.count))") {
                        let content = draft
                        draft = ""
                        Task {
                            await store.dispatchDuoTargets(content)
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.duoTargetIds.isEmpty)

                    Spacer()
                }
            }
            .padding(11)
            .background(StarryTheme.sidebarBg)
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
        }
        .padding(14)
        .background(StarryTheme.card.opacity(0.65))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private func duoEventRow(_ event: DuoEvent) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Circle()
                .fill(event.isError ? StarryTheme.rose : StarryTheme.accent)
                .frame(width: 7, height: 7)
                .padding(.top, 5)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 7) {
                    Text(event.kind.isEmpty ? "事件" : event.kind)
                    Text(event.source.isEmpty ? "系统" : event.source)
                    Text(formatEpoch(event.ts))
                }
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(event.isError ? StarryTheme.rose : StarryTheme.textMuted)
                Text(event.text)
                    .font(.system(size: 12))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .textSelection(.enabled)
            }
            Spacer(minLength: 0)
        }
        .padding(10)
        .background(event.isError ? StarryTheme.roseSoft.opacity(0.55) : StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
    }

    private var targetsColumn: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                columnTitle("执行端集合", icon: "person.3")
                Spacer()
                Menu {
                    let candidates = store.onlineSlots.filter {
                        $0.slotId != store.duoSourceId && !store.duoTargetIds.contains($0.slotId)
                    }
                    if candidates.isEmpty {
                        Text("没有可加入的在线节点")
                    } else {
                        ForEach(candidates) { slot in
                            Button(slot.label) {
                                store.addDuoTarget(slot.slotId)
                            }
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 11, weight: .semibold))
                        .frame(width: 26, height: 26)
                        .background(StarryTheme.card)
                        .overlay(RoundedRectangle(cornerRadius: 6).stroke(StarryTheme.border))
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                }
                .menuStyle(.borderlessButton)
                .help("添加节点")
            }

            Button("全部加入") {
                store.addAllOnlineDuoTargets()
            }
            .font(.system(size: 11, weight: .medium))
            .buttonStyle(.bordered)

            ScrollView {
                LazyVStack(spacing: 8) {
                    ForEach(store.duoTargetIds, id: \.self) { slotID in
                        if let slot = store.slot(for: slotID) {
                            duoTargetCard(slot)
                        }
                    }
                }
            }
            .frame(maxHeight: .infinity)
        }
        .padding(14)
        .background(StarryTheme.card.opacity(0.65))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private func duoTargetCard(_ slot: AgentSlot) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 7) {
                Circle()
                    .fill(duoSlotColor(slot))
                    .frame(width: 8, height: 8)
                Text(slot.label)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                Button {
                    store.removeDuoTarget(slot.slotId)
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                }
                .buttonStyle(.plain)
                .foregroundStyle(StarryTheme.textMuted)
            }
            HStack(spacing: 5) {
                duoPill(slot.role, color: StarryTheme.textSecondary)
                if !slot.backend.isEmpty {
                    duoPill(slot.backend, color: StarryTheme.accent)
                }
            }
            HStack(spacing: 7) {
                Button("看画面") {
                    store.selectedSlotId = slot.slotId
                    if !slot.tailscaleIp.isEmpty {
                        Task {
                            await store.openRustDesk(target: slot.tailscaleIp, metaKey: slot.slotId)
                        }
                    } else {
                        store.selectedTab = .remote
                    }
                }
                .font(.system(size: 10, weight: .medium))
                .buttonStyle(.bordered)

                Button("进终端") {
                    store.openTerminal(for: slot.slotId)
                }
                .font(.system(size: 10, weight: .medium))
                .buttonStyle(.bordered)
            }
        }
        .padding(10)
        .background(StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
    }

    private func columnTitle(_ title: String, icon: String) -> some View {
        Label(title, systemImage: icon)
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(StarryTheme.textPrimary)
    }

    private func duoPill(_ text: String, color: Color) -> some View {
        Text(text.isEmpty ? "未知" : text)
            .font(.system(size: 9, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .background(color.opacity(0.12))
            .clipShape(Capsule())
    }

    private func duoSlotColor(_ slot: AgentSlot) -> Color {
        if !slot.isOnline {
            return StarryTheme.textMuted
        }
        return slot.status.lowercased() == "busy" ? StarryTheme.amber : StarryTheme.green
    }

    private func sendToSource() {
        let content = draft
        draft = ""
        Task {
            await store.sendDuoToSource(content)
        }
    }
}

// MARK: - PTY terminal

struct PtyTerminalView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var subdir = ""
    @State private var lastSyncedWorkspace = ""
    @State private var useWorktree = false
    @State private var command = ""

    private var selectedSlot: AgentSlot? {
        store.slot(for: store.selectedSlotId) ?? store.onlineSlots.first
    }

    var body: some View {
        HSplitView {
            terminalSlotList
                .frame(minWidth: 196, idealWidth: 220, maxWidth: 260)
            terminalPane
                .frame(minWidth: 580)
        }
        .padding(14)
        .background(StarryTheme.bg)
        .onAppear {
            syncSubdir()
        }
        .onChange(of: store.selectedChat?.workspacePath ?? "") { _, _ in
            syncSubdir()
        }
        .onChange(of: store.selectedWorkspace) { _, _ in
            syncSubdir()
        }
    }

    private var terminalSlotList: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("在线节点")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)
            ScrollView {
                LazyVStack(spacing: 5) {
                    ForEach(store.onlineSlots) { slot in
                        Button {
                            store.selectedSlotId = slot.slotId
                        } label: {
                            HStack(spacing: 8) {
                                Circle()
                                    .fill(terminalSlotColor(slot))
                                    .frame(width: 8, height: 8)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(slot.label)
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(StarryTheme.textPrimary)
                                        .lineLimit(1)
                                    HStack(spacing: 4) {
                                        Text(slot.ptyActiveCount > 0 ? "运行中" : "空闲")
                                        if !slot.backend.isEmpty {
                                            Text("· \(slot.backend)")
                                        }
                                    }
                                    .font(.system(size: 9))
                                    .foregroundStyle(StarryTheme.textMuted)
                                }
                                Spacer(minLength: 0)
                                if slot.ptyActiveCount > 0 {
                                    Text("×\(slot.ptyActiveCount)")
                                        .font(.system(size: 9, weight: .semibold))
                                        .foregroundStyle(StarryTheme.accent)
                                }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(store.selectedSlotId == slot.slotId ? StarryTheme.accentSoft : StarryTheme.card)
                            .clipShape(RoundedRectangle(cornerRadius: 8))
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
        .padding(12)
        .background(StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
    }

    @ViewBuilder
    private var terminalPane: some View {
        if let slot = selectedSlot {
            VStack(spacing: 10) {
                terminalToolbar(slot)
                ScrollViewReader { proxy in
                    ScrollView {
                        Text(stripAnsi(store.ptyBuffers[slot.slotId] ?? ""))
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(StarryTheme.terminalText)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(14)
                            .id("terminal-output")
                    }
                    .background(StarryTheme.terminalBg)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
                    .onChange(of: store.ptyBuffers[slot.slotId] ?? "") { _, _ in
                        withAnimation(.easeOut(duration: 0.15)) {
                            proxy.scrollTo("terminal-output", anchor: .bottom)
                        }
                    }
                }
                terminalComposer(slot)
            }
        } else {
            ContentUnavailableView("暂无在线终端", systemImage: "terminal")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func terminalToolbar(_ slot: AgentSlot) -> some View {
        HStack(spacing: 9) {
            Picker("后端", selection: terminalBackendBinding(slot)) {
                ForEach(slot.availableBackends) { backend in
                    Text(backend.label)
                        .tag(backend.id)
                }
                if slot.ptyShell {
                    Text("shell")
                        .tag("shell")
                }
                if slot.availableBackends.isEmpty && !slot.ptyShell {
                    Text(slot.backend.isEmpty ? "自动推荐" : slot.backend)
                        .tag(slot.backend)
                }
            }
            .pickerStyle(.menu)
            .frame(maxWidth: 180)

            TextField("subdir", text: $subdir)
                .textFieldStyle(.roundedBorder)
                .frame(maxWidth: 190)

            Menu {
                Text("选择工作区")
                ForEach(store.workspaces) { workspace in
                    Button(workspace.name) {
                        subdir = workspace.path
                    }
                }
                ForEach(store.desktopDirs) { directory in
                    Button(directory.name) {
                        subdir = directory.path
                    }
                }
            } label: {
                Image(systemName: "folder")
            }
            .menuStyle(.borderlessButton)

            Toggle("Worktree 隔离", isOn: $useWorktree)
                .toggleStyle(.checkbox)
                .font(.system(size: 11))

            Spacer(minLength: 0)

            Button("启动") {
                Task {
                    await store.startPty(
                        slotId: slot.slotId,
                        backend: terminalBackend(slot),
                        subdir: subdir,
                        useWorktree: useWorktree
                    )
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(StarryTheme.accent)

            Button("中断") {
                Task {
                    await store.sendPtyInput(slotId: slot.slotId, data: "\u{3}")
                }
            }
            .buttonStyle(.bordered)

            Button("停止") {
                Task {
                    await store.stopPty(slotId: slot.slotId)
                }
            }
            .buttonStyle(.bordered)

            Button("清空") {
                store.ptyBuffers[slot.slotId] = ""
            }
            .buttonStyle(.bordered)
        }
    }

    private func terminalComposer(_ slot: AgentSlot) -> some View {
        VStack(spacing: 8) {
            HStack(spacing: 7) {
                TextField("输入终端命令…", text: $command)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        sendCommand(slot)
                    }
                Button("发送") {
                    sendCommand(slot)
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
                .disabled(command.isEmpty)
            }
            HStack(spacing: 6) {
                terminalKey("Enter", data: "", appendNewline: true, slot: slot)
                terminalKey("y", data: "y", appendNewline: false, slot: slot)
                terminalKey("n", data: "n", appendNewline: false, slot: slot)
                terminalKey("Tab", data: "\t", appendNewline: false, slot: slot)
                terminalKey("Esc", data: "\u{1b}", appendNewline: false, slot: slot)
                terminalKey("Ctrl+C", data: "\u{3}", appendNewline: false, slot: slot)
                Spacer()
            }
        }
    }

    private func terminalKey(_ title: String, data: String, appendNewline: Bool, slot: AgentSlot) -> some View {
        Button(title) {
            Task {
                await store.sendPtyInput(slotId: slot.slotId, data: data, appendNewline: appendNewline)
            }
        }
        .font(.system(size: 10, weight: .medium, design: .monospaced))
        .buttonStyle(.bordered)
    }

    private func terminalBackendBinding(_ slot: AgentSlot) -> Binding<String> {
        Binding(
            get: { store.ptyStates[slot.slotId]?.backend ?? slot.backend },
            set: { backend in
                if var state = store.ptyStates[slot.slotId] {
                    state.backend = backend
                    store.ptyStates[slot.slotId] = state
                } else {
                    store.ptyStates[slot.slotId] = PtySlotState(slotId: slot.slotId, backend: backend)
                }
            }
        )
    }

    private func terminalBackend(_ slot: AgentSlot) -> String {
        let value = store.ptyStates[slot.slotId]?.backend ?? slot.backend
        return value.isEmpty ? "" : value
    }

    private func sendCommand(_ slot: AgentSlot) {
        guard !command.isEmpty else {
            return
        }
        let value = command
        command = ""
        Task {
            await store.sendPtyInput(slotId: slot.slotId, data: value, appendNewline: true)
        }
    }

    private var activeWorkspacePath: String {
        if !store.selectedWorkspace.isEmpty {
            return store.selectedWorkspace
        }
        return store.selectedChat?.workspacePath ?? ""
    }

    private func syncSubdir() {
        let workspace = activeWorkspacePath
        if subdir.isEmpty || subdir == lastSyncedWorkspace {
            subdir = workspace
        }
        lastSyncedWorkspace = workspace
    }

    private func terminalSlotColor(_ slot: AgentSlot) -> Color {
        slot.status.lowercased() == "busy" ? StarryTheme.amber : StarryTheme.green
    }
}

// MARK: - Remote desktop

private enum RemoteCardItem: Identifiable {
    case remote(RemotePeer)
    case custom(CustomRemotePeer)

    var id: String {
        switch self {
        case let .remote(peer):
            return "remote-\(peer.id)"
        case let .custom(peer):
            return "custom-\(peer.id)"
        }
    }
}

struct RemoteDesktopView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var customName = ""
    @State private var customTarget = ""
    @State private var editedRemoteTargets: [String: String] = [:]

    private var cards: [RemoteCardItem] {
        store.remoteInfo.peers.map(RemoteCardItem.remote) + store.customPeers.map(RemoteCardItem.custom)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                remoteHeader
                customPeerBar
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 340), spacing: 14)], spacing: 14) {
                    ForEach(cards) { card in
                        remoteCard(card)
                    }
                }
            }
            .padding(18)
        }
        .background(StarryTheme.bg)
    }

    private var remoteHeader: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Label("远程桌面", systemImage: "desktopcomputer")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                remotePill(
                    store.remoteInfo.rustdeskInstalled
                        ? (store.remoteInfo.localRustdeskRunning ? "已安装 · 运行中" : "已安装 · 未打开")
                        : "未安装",
                    color: store.remoteInfo.rustdeskInstalled ? StarryTheme.green : StarryTheme.rose
                )
                if !store.remoteInfo.macTailscaleIp.isEmpty {
                    remotePill("本机 Tailscale · \(store.remoteInfo.macTailscaleIp)", color: StarryTheme.accent)
                }
                Spacer()
                Button("打开 RustDesk") {
                    Task {
                        await store.openRustDesk(target: "")
                    }
                }
                .buttonStyle(.bordered)
                Button("检测全部 (21118)") {
                    Task {
                        await store.probeAllRemote()
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
            }
            HStack(spacing: 7) {
                Image(systemName: "info.circle")
                Text("连接后若出现黑边，请在 RustDesk 顶部蓝色工具栏点击「自适应窗口」。")
            }
            .font(.system(size: 11))
            .foregroundStyle(StarryTheme.textSecondary)
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(StarryTheme.accentSoft.opacity(0.55))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
        .padding(14)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private var customPeerBar: some View {
        HStack(spacing: 8) {
            TextField("节点名称", text: $customName)
                .textFieldStyle(.roundedBorder)
                .frame(width: 180)
            TextField("IP / RustDesk ID", text: $customTarget)
                .textFieldStyle(.roundedBorder)
            Button("添加节点") {
                let name = customName.trimmingCharacters(in: .whitespacesAndNewlines)
                let target = customTarget.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !name.isEmpty, !target.isEmpty else {
                    return
                }
                store.addCustomPeer(name: name, target: target)
                customName = ""
                customTarget = ""
            }
            .buttonStyle(.borderedProminent)
            .tint(StarryTheme.accent)
        }
        .padding(12)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
    }

    @ViewBuilder
    private func remoteCard(_ card: RemoteCardItem) -> some View {
        switch card {
        case let .remote(peer):
            peerCard(
                key: peer.id,
                name: peer.hostName,
                slotID: peer.slotId,
                target: peer.tailscaleIp,
                online: peer.online,
                relay: peer.relay,
                direct: peer.direct,
                custom: false,
                editableTarget: true
            )
        case let .custom(peer):
            peerCard(
                key: peer.id,
                name: peer.name,
                slotID: "",
                target: peer.target,
                online: true,
                relay: "",
                direct: nil,
                custom: true,
                editableTarget: false
            )
        }
    }

    private func peerCard(
        key: String,
        name: String,
        slotID: String,
        target: String,
        online: Bool,
        relay: String,
        direct: Bool?,
        custom: Bool,
        editableTarget: Bool
    ) -> some View {
        let probe = store.remoteProbes[key]
        let targetBinding = Binding<String>(
            get: { editedRemoteTargets[key] ?? target },
            set: { value in
                editedRemoteTargets[key] = value
            }
        )
        let activeTarget = editedRemoteTargets[key] ?? target
        let backupBinding = Binding<String>(
            get: { store.backupRustDeskIDs[key] ?? "" },
            set: { value in
                store.setBackupRustDeskID(value, for: key)
            }
        )
        let validBackup = (store.backupRustDeskIDs[key] ?? "").allSatisfy(\.isNumber)
            && (6...15).contains((store.backupRustDeskIDs[key] ?? "").count)

        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Circle()
                    .fill(online ? StarryTheme.green : StarryTheme.textMuted)
                    .frame(width: 8, height: 8)
                Text(name)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                remotePill(online ? "在线" : "离线", color: online ? StarryTheme.green : StarryTheme.textMuted)
                if custom {
                    Button {
                        store.removeCustomPeer(id: key)
                    } label: {
                        Image(systemName: "xmark")
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(StarryTheme.textMuted)
                }
            }

            if !slotID.isEmpty {
                Text(slotID)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(StarryTheme.textMuted)
            }

            HStack(spacing: 6) {
                remotePill(
                    "21118 · \(probe == nil ? "未检测" : (probe?.reachable == true ? "可达" : "不可达"))",
                    color: probe == nil ? StarryTheme.textMuted : (probe?.reachable == true ? StarryTheme.green : StarryTheme.rose)
                )
                if let probe {
                    let route = probe.direct == true ? "直连" : (probe.route.isEmpty ? "DERP" : probe.route)
                    remotePill("\(route) · \(probe.latencyMs ?? probe.tcpMs ?? 0) ms", color: StarryTheme.accent)
                } else if !relay.isEmpty || direct != nil {
                    let route = direct == true ? "直连" : (relay.isEmpty ? "DERP" : "DERP(\(relay))")
                    remotePill(route, color: StarryTheme.accent)
                }
            }

            TextField("目标 IP / RustDesk ID", text: editableTarget ? targetBinding : .constant(target))
                .textFieldStyle(.roundedBorder)
                .disabled(!editableTarget)
            if custom {
                Text("自定义节点目标已保存")
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
            }

            HStack(spacing: 6) {
                TextField("备用 RustDesk ID（6–15 位）", text: backupBinding)
                    .textFieldStyle(.roundedBorder)
                Text(store.lastConnectedAt[key] == nil ? "从未连接" : formatEpoch(store.lastConnectedAt[key]))
                    .font(.system(size: 9))
                    .foregroundStyle(StarryTheme.textMuted)
            }

            HStack(spacing: 7) {
                Button("连接桌面") {
                    Task {
                        await store.openRustDesk(target: activeTarget, metaKey: key)
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)

                if validBackup {
                    Button("用 ID 连接") {
                        Task {
                            await store.openRustDesk(target: store.backupRustDeskIDs[key] ?? "", metaKey: key)
                        }
                    }
                    .buttonStyle(.bordered)
                }

                Button("复制 IP") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(activeTarget, forType: .string)
                    store.showToast("已复制目标地址")
                }
                .buttonStyle(.bordered)

                Button("检测延迟") {
                    Task {
                        await store.probeRemote(host: activeTarget, metaKey: key)
                    }
                }
                .buttonStyle(.bordered)
            }
            .font(.system(size: 10, weight: .medium))
        }
        .padding(13)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private func remotePill(_ title: String, color: Color) -> some View {
        Text(title)
            .font(.system(size: 9, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .background(color.opacity(0.12))
            .clipShape(Capsule())
    }
}
