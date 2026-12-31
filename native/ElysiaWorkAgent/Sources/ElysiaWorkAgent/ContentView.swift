import SwiftUI
import AppKit

struct ContentView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var showOffline = false
    @State private var showPipelines = false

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
    }

    // MARK: - Sidebar

    private var sidebar: some View {
        VStack(spacing: 0) {
            sidebarHeader

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    sidebarSection(
                        title: "控制层",
                        addTitle: "＋ 添加 Planner",
                        role: "planner",
                        slots: store.plannerSlots.filter { $0.isOnline }
                    )

                    sidebarSection(
                        title: "执行节点",
                        addTitle: "＋ 添加 Coder",
                        role: "coder",
                        slots: store.coderSlots.filter { $0.isOnline }
                    )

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
                .padding(.horizontal, 14)
                .padding(.vertical, 14)
            }

            sidebarFooter
        }
        .background(StarryTheme.sidebarBg)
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
        slots: [AgentSlot]
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textSecondary)
                Spacer()
                Button(addTitle) {
                    store.addAgentInitialRole = role
                    store.showAddAgentSheet = true
                }
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(StarryTheme.accent)
                .buttonStyle(.plain)
            }

            if slots.isEmpty {
                Text("暂无在线节点")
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
                    NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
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
                case .chat:
                    ChatView(store: store)
                case .duo:
                    DuoView(store: store)
                case .cli:
                    PtyTerminalView(store: store)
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
                    Text(slot.label)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                        .lineLimit(1)
                    if slot.manualBackend {
                        statusBadge("已锁定", color: StarryTheme.amber, background: StarryTheme.amberSoft)
                    }
                    if slot.isDefaultPlanner || store.defaultPlanner == slot.slotId {
                        statusBadge("默认 Planner", color: StarryTheme.accent, background: StarryTheme.accentSoft)
                    }
                }

                Text(hostText)
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
                    .lineLimit(1)

                HStack(spacing: 5) {
                    Text(isReservedUnconnected ? "待接入" : slot.statusChinese)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(slotStatusColor(slot))
                    if !slot.backend.isEmpty {
                        statusBadge(slot.backend, color: StarryTheme.textSecondary, background: StarryTheme.card)
                    }
                    if slot.ptyActiveCount > 0 {
                        statusBadge("PTY ×\(slot.ptyActiveCount)", color: StarryTheme.accent, background: StarryTheme.accentSoft)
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
            Button("打开 CLI 终端") {
                store.selectedSlotId = slot.slotId
                store.selectedTab = .cli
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
