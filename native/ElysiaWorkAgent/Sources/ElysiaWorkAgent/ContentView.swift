import SwiftUI
import AppKit

struct ContentView: View {
    @ObservedObject var store: WorkbenchStore
    @Environment(\.openSettings) private var openSettings
    @State private var showOffline = false
    @State private var showPipelines = false
    @State private var showAvailableDuo = true

    private static let appIconImage: NSImage = NSApp.applicationIconImage

    var body: some View {
        NavigationSplitView {
            sidebar
                .frame(minWidth: 256, idealWidth: 280, maxWidth: 340)
                .navigationSplitViewColumnWidth(min: 256, ideal: 280, max: 340)
        } detail: {
            detailArea
        }
        .background(StarryTheme.bg)
        .preferredColorScheme(.light)
        .sheet(
            item: Binding(
                get: { store.detailSlot },
                set: { value in
                    if value == nil {
                        store.detailSlotId = nil
                    }
                }
            )
        ) { slot in
            SlotDetailSheet(store: store, slot: slot)
        }
        .sheet(isPresented: $store.showAddAgentSheet) {
            AddAgentSheet(store: store)
        }
        .sheet(item: $store.workspaceModalChat) { chat in
            ChatWorkspaceSheet(store: store, chat: chat)
        }
        .sheet(item: $store.renameChatTarget) { chat in
            RenameChatSheet(store: store, chat: chat)
        }
        .sheet(isPresented: $store.showCommandPalette) {
            CommandPaletteSheet(store: store)
        }
        .sheet(isPresented: $store.showPendingReviewsSheet) {
            PendingReviewsSheet(store: store)
        }
        .onAppear {
            if !store.offlineItems.isEmpty {
                showOffline = true
            }
        }
        .onChange(of: store.offlineItems.count) { _, count in
            if count > 0 {
                showOffline = true
            }
        }
        .onChange(of: store.duoTargetIds) { _, targetIDs in
            if targetIDs.isEmpty {
                showAvailableDuo = true
            }
        }
        .onChange(of: showAvailableDuo) { _, isExpanded in
            if store.duoTargetIds.isEmpty && !isExpanded {
                showAvailableDuo = true
            }
        }
    }

    // MARK: - Sidebar

    private var sidebar: some View {
        VStack(spacing: 0) {
            sidebarHeader

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    if !store.pendingReviews.isEmpty {
                        Button {
                            store.showPendingReviewsSheet = true
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: "checkmark.seal.fill")
                                    .foregroundStyle(StarryTheme.amber)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("待审查 (\(store.pendingReviews.count))")
                                        .font(.system(size: 12, weight: .semibold))
                                    Text("点击交接 Planner")
                                        .font(.system(size: 10))
                                        .foregroundStyle(StarryTheme.textSecondary)
                                }
                                Spacer(minLength: 0)
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 10, weight: .semibold))
                                    .foregroundStyle(StarryTheme.amber)
                            }
                            .foregroundStyle(StarryTheme.textPrimary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 9)
                            .background(StarryTheme.amberSoft)
                            .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.amber.opacity(0.45)))
                            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                        }
                        .buttonStyle(.plain)
                    }

                    switch store.selectedTab {
                    case .cliDirect:
                        sidebarSection(
                            title: "控制层（CLI 直控）",
                            addTitle: "＋ 添加 Planner",
                            role: "planner",
                            slots: cliControlSlots
                        )
                        sidebarSection(
                            title: "执行节点（CLI·PTY）",
                            addTitle: "＋ 添加 Coder",
                            role: "coder",
                            slots: cliExecutionSlots
                        )
                        if !mcpBridgeNodes.isEmpty {
                            mcpBridgeNodesDisclosure
                        }
                        if !pureAPINodes.isEmpty {
                            apiNodesDisclosure
                        }
                    case .duo:
                        duoSourceSection
                        duoTargetSection
                        guiBridgeTargetsSection
                        availableDuoNodesDisclosure
                    case .remote:
                        sidebarSection(
                            title: "在线远程设备",
                            addTitle: "",
                            role: "coder",
                            slots: remoteOnlineSlots
                        )
                    }

                    if (store.selectedTab == .duo || store.selectedTab == .remote) && !store.offlineItems.isEmpty {
                        offlineDisclosure
                    }

                    if store.selectedTab != .remote {
                        pipelinesDisclosure
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 14)
            }

            sidebarFooter
        }
        .background(StarryTheme.sidebarBg)
    }

    private var cliControlSlots: [AgentSlot] {
        let rawBrain = store.selectedChat?.brain.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
        let brain = rawBrain.hasPrefix("cli:") ? String(rawBrain.dropFirst("cli:".count)) : rawBrain
        return store.onlineSlots
            .filter { slot in
                let backend = slot.backend.lowercased()
                guard backend.hasPrefix("cli:") else { return false }
                let role = slot.role.lowercased()
                return role == "planner"
                    || role == "reviewer"
                    || slot.isDefaultPlanner
                    || (!brain.isEmpty && cliNodeMatches(slot, brain: brain))
            }
            .sorted { lhs, rhs in
                let lhsMatches = !brain.isEmpty && cliNodeMatches(lhs, brain: brain)
                let rhsMatches = !brain.isEmpty && cliNodeMatches(rhs, brain: brain)
                if lhsMatches != rhsMatches {
                    return lhsMatches && !rhsMatches
                }
                return lhs.slotId.localizedCaseInsensitiveCompare(rhs.slotId) == .orderedAscending
            }
    }

    private var cliExecutionSlots: [AgentSlot] {
        let controlIDs = Set(cliControlSlots.map(\.slotId))
        return store.onlineSlots.filter { slot in
            let backend = slot.backend.lowercased()
            let isCLIOrPTY = backend.hasPrefix("cli:")
                || backend == "mcp:codex-mac"
                || slot.ptyShell
                || slot.ptyActiveCount > 0
            return isCLIOrPTY
                && !controlIDs.contains(slot.slotId)
        }
    }

    private var mcpBridgeNodes: [AgentSlot] {
        store.onlineSlots.filter {
            let backend = $0.backend.lowercased()
            return backend.hasPrefix("mcp:") && backend != "mcp:codex-mac"
        }
    }

    private var pureAPINodes: [AgentSlot] {
        store.onlineSlots.filter {
            $0.backend.lowercased() == "api" && !$0.ptyShell && $0.ptyActiveCount == 0
        }
    }

    private var remoteOnlineSlots: [AgentSlot] {
        store.onlineSlots.filter {
            !$0.tailscaleIp.isEmpty || !["mac-codex", "mac-antigravity", "mac-gemini"].contains($0.slotId.lowercased())
        }
    }

    private var duoSourceSection: some View {
        sidebarSection(
            title: "控制层（当前发起端）",
            addTitle: "",
            role: "planner",
            slots: store.duoSourceId.isEmpty ? [] : store.slot(for: store.duoSourceId).map { [$0] } ?? [],
            emptyMessage: store.duoSourceId.isEmpty ? "请在右侧或上方选择发起端" : "暂无在线发起端"
        )
    }

    private var duoTargetSection: some View {
        sidebarSection(
            title: "执行节点（已选执行端）",
            addTitle: "",
            role: "coder",
            slots: store.duoTargetIds.compactMap { store.slot(for: $0) }.filter(\.isOnline)
        )
    }

    private var guiBridgeTargetsSection: some View {
        let controlLayerName = store.slot(for: store.duoSourceId)?.displayLabel(in: .duo)
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased() ?? ""
        let targets = store.guiBridgeTargets.filter { target in
            target.displayName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() != controlLayerName
        }

        return VStack(alignment: .leading, spacing: 6) {
            Label("本机 GUI 桌面端（GUI·AX）", systemImage: "macwindow.on.rectangle")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)

            ForEach(targets) { target in
                HStack(spacing: 8) {
                    Circle()
                        .fill(target.isOnline ? StarryTheme.green : StarryTheme.textMuted)
                        .frame(width: 8, height: 8)

                    Text(target.displayName)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                        .lineLimit(1)

                    Spacer(minLength: 0)
                    statusBadge("GUI·AX", color: StarryTheme.accent, background: StarryTheme.accentSoft)
                }
                .padding(.horizontal, 9)
                .padding(.vertical, 8)
                .background(StarryTheme.card.opacity(0.5))
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            }
        }
        .padding(.top, 2)
    }

    private var availableDuoNodesDisclosure: some View {
        let available = store.onlineSlots.filter {
            let backend = $0.backend.lowercased()
            let isMacAntigravity = $0.slotId.lowercased() == "mac-antigravity"
            let isPureCLI = backend == "mcp:codex-mac"
                || (backend.hasPrefix("cli:") && !isMacAntigravity)
            return $0.slotId != store.duoSourceId
                && !store.duoTargetIds.contains($0.slotId)
                && !isPureCLI
        }
        return DisclosureGroup(isExpanded: $showAvailableDuo) {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(available) { slot in
                    AgentRowView(store: store, slot: slot)
                }
            }
            .padding(.top, 6)
        } label: {
            sidebarDisclosureLabel("可加入节点 (\(available.count))", icon: "plus.circle")
        }
    }

    private var mcpBridgeNodesDisclosure: some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(mcpBridgeNodes) { slot in
                    AgentRowView(store: store, slot: slot)
                }
            }
            .padding(.top, 6)
        } label: {
            sidebarDisclosureLabel("MCP 桥接节点 (\(mcpBridgeNodes.count))", icon: "desktopcomputer")
        }
    }

    private var apiNodesDisclosure: some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(pureAPINodes) { slot in
                    AgentRowView(store: store, slot: slot)
                }
            }
            .padding(.top, 6)
        } label: {
            sidebarDisclosureLabel("纯 API 节点 (\(pureAPINodes.count))", icon: "network")
        }
    }

    private var offlineDisclosure: some View {
        DisclosureGroup(isExpanded: $showOffline) {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(store.offlineItems) { slot in
                    AgentRowView(store: store, slot: slot)
                }
            }
            .padding(.top, 6)
        } label: {
            sidebarDisclosureLabel("离线设备 (\(store.offlineItems.count))", icon: "moon.zzz")
        }
    }

    private var pipelinesDisclosure: some View {
        DisclosureGroup(isExpanded: $showPipelines) {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(store.pipelines.prefix(12))) { pipeline in
                    pipelineRow(pipeline)
                }
            }
            .padding(.top, 6)
        } label: {
            sidebarDisclosureLabel("最近流水线 (\(store.pipelines.count))", icon: "point.3.connected.trianglepath.dotted")
        }
    }

    private func cliNodeMatches(_ slot: AgentSlot, brain: String) -> Bool {
        let backend = slot.backend.lowercased()
        let backendBrain = String(backend.dropFirst("cli:".count))
        return backendBrain == brain
            || backendBrain.contains(brain)
            || slot.slotId.lowercased().contains(brain)
            || slot.displayName.lowercased().contains(brain)
    }

    private var sidebarHeader: some View {
        HStack(spacing: 10) {
            Image(nsImage: Self.appIconImage)
                .resizable()
                .frame(width: 28, height: 28)
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))

            VStack(alignment: .leading, spacing: 2) {
                Text(AppInfo.displayName)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                connectionPill
            }

            Spacer(minLength: 4)

            Button {
                store.showCommandPalette = true
            } label: {
                Text("⌘K")
                    .font(.system(size: 11, weight: .medium, design: .rounded))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 4)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 5).stroke(StarryTheme.border))
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 13)
        .overlay(alignment: .bottom) {
            Rectangle()
                .fill(StarryTheme.border)
                .frame(height: 1)
        }
    }

    private var connectionPill: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(connectionColor)
                .frame(width: 7, height: 7)
            Text(store.connectionState.rawValue)
                .font(.system(size: 11))
                .foregroundStyle(StarryTheme.textSecondary)
        }
    }

    private var connectionColor: Color {
        switch store.connectionState {
        case .connected:
            return StarryTheme.green
        case .connecting, .startingBackend:
            return StarryTheme.amber
        case .disconnected:
            return StarryTheme.textMuted
        }
    }

    private func sidebarSection(
        title: String,
        addTitle: String,
        role: String,
        slots: [AgentSlot],
        emptyMessage: String = "暂无在线节点"
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textSecondary)
                Spacer()
                if !addTitle.isEmpty {
                    Button(addTitle) {
                        store.addAgentInitialRole = role
                        store.showAddAgentSheet = true
                    }
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(StarryTheme.accent)
                    .buttonStyle(.plain)
                }
            }

            if slots.isEmpty {
                Text(emptyMessage)
                    .font(.system(size: 11))
                    .foregroundStyle(StarryTheme.textMuted)
                    .padding(.vertical, 4)
            } else {
                ForEach(slots) { slot in
                    AgentRowView(store: store, slot: slot)
                }
            }
        }
    }

    private func sidebarDisclosureLabel(_ title: String, icon: String) -> some View {
        HStack(spacing: 7) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(StarryTheme.textMuted)
            Text(title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(StarryTheme.textSecondary)
        }
    }

    private func pipelineRow(_ pipeline: PipelineItem) -> some View {
        HStack(spacing: 8) {
            statusPill(text: pipeline.status, color: pipelineStatusColor(pipeline.status))
            VStack(alignment: .leading, spacing: 2) {
                Text(pipeline.requirement.isEmpty ? pipeline.id : pipeline.requirement)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .lineLimit(1)
                Text(formatEpoch(pipeline.updatedAt ?? pipeline.createdAt))
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 7)
        .background(StarryTheme.card.opacity(0.7))
        .overlay(RoundedRectangle(cornerRadius: 7).stroke(StarryTheme.border))
    }

    private var sidebarFooter: some View {
        VStack(spacing: 8) {
            Divider()
                .overlay(StarryTheme.border)
            HStack(spacing: 8) {
                Text(AppInfo.versionBadge)
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
                Spacer()
                Button {
                    NSApp.activate(ignoringOtherApps: true)
                    openSettings()
                } label: {
                    Image(systemName: "gearshape")
                }
                .help("设置")

                Button {
                    Task {
                        await store.refreshAll()
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .help("刷新")
            }
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(StarryTheme.textSecondary)
        }
        .padding(.horizontal, 14)
        .padding(.bottom, 12)
    }

    // MARK: - Detail area

    private var detailArea: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Picker("工作区", selection: $store.selectedTab) {
                    ForEach(WorkbenchTab.allCases) { tab in
                        Label(tab.title, systemImage: tab.icon)
                            .tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(maxWidth: 560)

                if let slot = store.slot(for: store.selectedSlotId) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(slotStatusColor(slot))
                            .frame(width: 7, height: 7)
                        Text(slot.label)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(StarryTheme.textSecondary)
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .background(StarryTheme.sidebarBg)
                    .clipShape(Capsule())
                }

                Spacer()

                if !store.pendingReviews.isEmpty {
                    Button {
                        store.showPendingReviewsSheet = true
                    } label: {
                        Label("待审查 (\(store.pendingReviews.count))", systemImage: "checkmark.seal.fill")
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(StarryTheme.amber)
                }

                Button {
                    Task {
                        await store.refreshAll()
                    }
                } label: {
                    Label("刷新", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .foregroundStyle(StarryTheme.textSecondary)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
            .background(StarryTheme.card)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(StarryTheme.border)
                    .frame(height: 1)
            }

            Group {
                switch store.selectedTab {
                case .cliDirect:
                    ChatView(store: store)
                case .duo:
                    DuoView(store: store)
                case .remote:
                    RemoteDesktopView(store: store)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(StarryTheme.bg)
        .overlay(alignment: .bottomTrailing) {
            Group {
                if let toast = store.toastMessage {
                    HStack(spacing: 8) {
                        Image(systemName: store.toastIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                        Text(toast)
                            .lineLimit(2)
                    }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(store.toastIsError ? StarryTheme.rose : StarryTheme.green)
                    .padding(.horizontal, 13)
                    .padding(.vertical, 10)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.borderStrong))
                    .shadow(color: .black.opacity(0.08), radius: 10, y: 4)
                    .padding(18)
                    .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .animation(.easeInOut(duration: 0.2), value: store.toastMessage)
        }
    }
}

// MARK: - Sidebar agent row

struct AgentRowView: View {
    @ObservedObject var store: WorkbenchStore
    let slot: AgentSlot
    @State private var isHovered = false
    @State private var lastTapAt: Date = .distantPast

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Circle()
                .fill(slotStatusColor(slot))
                .frame(width: 8, height: 8)
                .padding(.top, 4)

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 5) {
                    Text(slot.displayLabel(in: store.selectedTab))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                        .lineLimit(1)
                }

                Text(hostText)
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
                    .lineLimit(1)

                HStack(spacing: 5) {
                    Text(isReservedUnconnected ? "待接入" : slot.statusChinese)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(slotStatusColor(slot))
                    let badgeText = slot.displayBackendBadge(in: store.selectedTab)
                    if !badgeText.isEmpty {
                        let backend = slot.backend.lowercased()
                        let isMCPBridge = backend.hasPrefix("mcp:")
                        let isDesktopGUI = badgeText == "GUI·桌面端"
                        let badgeColor = isMCPBridge || isDesktopGUI ? StarryTheme.accent : StarryTheme.textSecondary
                        let badgeBackground = isMCPBridge || isDesktopGUI ? StarryTheme.accentSoft : StarryTheme.card
                        statusBadge(badgeText, color: badgeColor, background: badgeBackground)
                            .help(backend == "api" ? "仅代表 Worker API 通道在线，不代表桌面端已安装或运行" : (backend == "mcp:codex-mac" ? "本机 Codex CLI 的 MCP 封装通道（非直接操控桌面端 GUI 窗口）" : (isMCPBridge ? "桌面端 MCP 桥接通道：\(slot.backend)（非 CLI 终端）" : "后端：\(slot.backend)")))
                    }
                    if slot.ptyActiveCount > 0 {
                        statusBadge("PTY ×\(slot.ptyActiveCount)", color: StarryTheme.accent, background: StarryTheme.accentSoft)
                    }
                    if slot.manualBackend {
                        statusBadge("已锁定", color: StarryTheme.amber, background: StarryTheme.amberSoft)
                    }
                    if slot.isDefaultPlanner || store.defaultPlanner == slot.slotId {
                        statusBadge("默认 Planner", color: StarryTheme.accent, background: StarryTheme.accentSoft)
                    }
                }
            }

            Spacer(minLength: 0)

            Button {
                store.detailSlotId = slot.slotId
            } label: {
                Image(systemName: "info.circle")
                    .font(.system(size: 11))
                    .foregroundStyle(StarryTheme.textMuted)
            }
            .buttonStyle(.plain)
            .contentShape(Rectangle())
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 8)
        .background(
            store.selectedSlotId == slot.slotId
                ? StarryTheme.accentSoft.opacity(0.7)
                : (isHovered ? StarryTheme.card : StarryTheme.card.opacity(0.5))
        )
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .onHover { hovering in
            isHovered = hovering
        }
        .contentShape(Rectangle())
        .onTapGesture {
            let now = Date()
            store.selectedSlotId = slot.slotId
            if now.timeIntervalSince(lastTapAt) < 0.35 {
                store.detailSlotId = slot.slotId
                lastTapAt = .distantPast
            } else {
                lastTapAt = now
            }
        }
        .contextMenu {
            Button("详情") {
                store.detailSlotId = slot.slotId
            }
            if slot.role != "coder" {
                Button("设为默认 Planner") {
                    Task {
                        await store.patchBinding(slotId: slot.slotId, isDefaultPlanner: true)
                    }
                }
            }
            if slot.hasTerminalBackend {
                Button("打开 CLI 终端") {
                    store.openTerminal(for: slot.slotId)
                }
            }
            if !slotPrimaryApp(slot).isEmpty {
                Button("打开桌面软件") {
                    Task {
                        await store.openLocalApp(slotPrimaryApp(slot))
                    }
                }
            }
            if !slot.tailscaleIp.isEmpty {
                Button("RustDesk 远程画面") {
                    Task {
                        await store.openRustDesk(target: slot.tailscaleIp, metaKey: slot.slotId)
                    }
                }
            }
            Button("健康探测") {
                Task {
                    _ = await store.probeSlotHealth(slotId: slot.slotId)
                }
            }
            Button("同步 Worker") {
                Task {
                    await store.syncWorker(slotId: slot.slotId)
                }
            }
        }
    }

    private var isReservedUnconnected: Bool {
        !store.slots.contains(where: { $0.slotId == slot.slotId }) && store.binding(for: slot.slotId) != nil
    }

    private var hostText: String {
        let host = slot.hostName.isEmpty ? slot.slotId : slot.hostName
        if slot.tailscaleIp.isEmpty {
            return host
        }
        return "\(host) · \(slot.tailscaleIp)"
    }
}

// MARK: - Shared view helpers

private func slotStatusColor(_ slot: AgentSlot) -> Color {
    if !slot.isOnline {
        return StarryTheme.textMuted
    }
    return slot.status.lowercased() == "busy" ? StarryTheme.amber : StarryTheme.green
}

private func pipelineStatusColor(_ status: String) -> Color {
    switch status.lowercased() {
    case "done", "completed", "success", "succeeded":
        return StarryTheme.green
    case "failed", "error":
        return StarryTheme.rose
    case "running", "working", "in_progress":
        return StarryTheme.accent
    default:
        return StarryTheme.amber
    }
}

private func statusPill(text: String, color: Color) -> some View {
    Text(text.isEmpty ? "未知" : text)
        .font(.system(size: 9, weight: .semibold))
        .foregroundStyle(color)
        .padding(.horizontal, 6)
        .padding(.vertical, 3)
        .background(color.opacity(0.12))
        .clipShape(Capsule())
}

private func statusBadge(_ text: String, color: Color, background: Color) -> some View {
    Text(text)
        .font(.system(size: 9, weight: .medium))
        .foregroundStyle(color)
        .padding(.horizontal, 5)
        .padding(.vertical, 2)
        .background(background)
        .clipShape(Capsule())
}
