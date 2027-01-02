import SwiftUI
import AgentGuiBridgeCore

// MARK: - Duo view

struct DuoView: View {
    @ObservedObject var store: WorkbenchStore
    @State private var draft = ""
    @State private var manualCopyReply = ""

    private let emptyStateMessage = "双端交流用于跨桌面端 Agent（MCP 桌面端 / 节点通道）协同派发。左侧选发起端，右侧勾选执行端，可直接并发下发指令。"

    var body: some View {
        HStack(spacing: 10) {
            initiatorColumn
                .frame(minWidth: 195, idealWidth: 215, maxWidth: 240)
                .frame(maxHeight: .infinity)

            timelineColumn
                .frame(minWidth: 215, maxWidth: .infinity)
                .frame(maxHeight: .infinity)

            targetsColumn
                .frame(minWidth: 215, idealWidth: 245, maxWidth: 290)
                .frame(maxHeight: .infinity)
        }
        .padding(10)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(StarryTheme.bg)
        .onAppear {
            ensureDuoSelection()
            if store.connectionState != .connected {
                Task { _ = await store.ensureBackendRunning() }
            }
            Task {
                await store.refreshGuiBridges()
                store.startEmbeddedGuiBridgeIfNeeded()
            }
        }
        .onChange(of: store.defaultPlanner) { _, _ in
            ensureDuoSelection()
        }
        .onChange(of: store.onlineSlots.map { $0.slotId }) { _, _ in
            ensureDuoSelection()
        }
        .onChange(of: store.duoSourceId) { _, _ in
            ensureDuoSelection()
        }
    }

    private var initiatorColumn: some View {
        VStack(alignment: .leading, spacing: 11) {
            columnTitle("发起端桌面端", icon: "arrow.up.right.circle")

            Picker("选择发起端", selection: $store.duoSourceId) {
                Text("选择源端")
                    .tag("")
                ForEach(store.onlineSlots) { slot in
                    Text("● \(slot.displayLabel(in: .duo))")
                        .tag(slot.slotId)
                }
                ForEach(store.slots.filter { !$0.isOnline }) { slot in
                    Text("○ \(slot.displayLabel(in: .duo))")
                        .tag(slot.slotId)
                }
            }
            .pickerStyle(.menu)
            .frame(maxWidth: .infinity, alignment: .leading)

            if let source = store.slot(for: store.duoSourceId) {
                sourceStatusCard(source)
                sourceActions(source)
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    Text("等待在线发起端")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                    Text("连接桌面端后会自动选择默认 Planner，也可以从上方 picker 手动选择。")
                        .font(.system(size: 10))
                        .foregroundStyle(StarryTheme.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(StarryTheme.card)
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
            }

            HStack {
                Text("最近 10 条日志")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(StarryTheme.textSecondary)
                Spacer()
                Button {
                    Task {
                        await store.refreshAll()
                    }
                } label: {
                    Label("刷新", systemImage: "arrow.clockwise")
                        .font(.system(size: 10, weight: .medium))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            sourceLogs
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(14)
        .background(StarryTheme.card.opacity(0.65))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private func sourceStatusCard(_ source: AgentSlot) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .top, spacing: 7) {
                Circle()
                    .fill(duoSlotColor(source))
                    .frame(width: 9, height: 9)
                    .padding(.top, 3)
                VStack(alignment: .leading, spacing: 3) {
                    Text(source.displayLabel(in: .duo))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(StarryTheme.textPrimary)
                        .lineLimit(1)
                    Text(source.isOnline ? source.statusChinese : "离线")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(duoSlotColor(source))
                }
                Spacer(minLength: 0)
                if source.ptyActiveCount > 0 {
                    Text("PTY ×\(source.ptyActiveCount)")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(StarryTheme.amber)
                }
            }

            statusLine("主机", source.hostName.isEmpty ? "未提供" : source.hostName)
            statusLine("Tailscale", source.tailscaleIp.isEmpty ? "未提供" : source.tailscaleIp)

            HStack(spacing: 5) {
                duoPill(source.role, color: StarryTheme.textSecondary)
                let backendBadge = source.displayBackendBadge(in: .duo)
                if !backendBadge.isEmpty {
                    duoPill(backendBadge, color: StarryTheme.accent)
                }
            }

            let activity = [source.currentStage, source.currentCommand]
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            if !activity.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("当前任务")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(StarryTheme.textMuted)
                    Text(activity.joined(separator: " · "))
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(StarryTheme.textSecondary)
                        .lineLimit(2)
                        .textSelection(.enabled)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
    }

    private func sourceActions(_ source: AgentSlot) -> some View {
        LazyVGrid(
            columns: [GridItem(.flexible(minimum: 90)), GridItem(.flexible(minimum: 90))],
            alignment: .leading,
            spacing: 7
        ) {
            if !slotPrimaryApp(source).isEmpty {
                Button {
                    Task {
                        await store.openLocalApp(slotPrimaryApp(source), fromDuo: true)
                    }
                } label: {
                    Label("打开桌面软件", systemImage: "macwindow")
                }
                .buttonStyle(.bordered)
            }

            Button {
                Task {
                    await store.installProtocolSkill(targets: ["all"])
                }
            } label: {
                Label("同步协议 Skill", systemImage: "doc.badge.gearshape")
            }
            .buttonStyle(.bordered)

            if !source.tailscaleIp.isEmpty {
                Button {
                    openRemoteView(for: source)
                } label: {
                    Label("看画面", systemImage: "rectangle.inset.filled")
                }
                .buttonStyle(.bordered)
            }
        }
        .font(.system(size: 10, weight: .medium))
        .controlSize(.small)
    }

    private var sourceLogs: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 5) {
                if let source = store.slot(for: store.duoSourceId), !source.logs.isEmpty {
                    ForEach(Array(source.logs.suffix(10).reversed().enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(StarryTheme.textSecondary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 1)
                    }
                } else {
                    Text("暂无日志")
                        .font(.system(size: 10))
                        .foregroundStyle(StarryTheme.textMuted)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .padding(9)
        .background(StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.border))
    }

    private var timelineColumn: some View {
        VStack(alignment: .leading, spacing: 10) {
            columnTitle("时间线与协同派发", icon: "point.3.connected.trianglepath.dotted")

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        if store.duoEvents.isEmpty {
                            VStack(alignment: .leading, spacing: 8) {
                                Image(systemName: "arrow.left.arrow.right.circle")
                                    .font(.system(size: 24))
                                    .foregroundStyle(StarryTheme.accent)
                                Text(emptyStateMessage)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(StarryTheme.textPrimary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(16)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(StarryTheme.card)
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(StarryTheme.border))
                        } else {
                            ForEach(store.duoEvents) { event in
                                duoEventRow(event)
                                    .id(event.id)
                            }
                        }
                    }
                    .padding(.vertical, 2)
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

            HStack(spacing: 7) {
                Text("快捷模板")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(StarryTheme.textMuted)
                quickTemplateButton("同步状态")
                quickTemplateButton("检查改动")
                quickTemplateButton("运行测试")
                Spacer(minLength: 0)
            }

            HStack(alignment: .bottom, spacing: 8) {
                TextField("输入要转发或派发的消息…", text: $draft, axis: .vertical)
                    .lineLimit(1...3)
                    .textFieldStyle(.plain)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .frame(minHeight: 34)
                    .layoutPriority(1)
                    .background(StarryTheme.card)
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.borderStrong))
                    .onSubmit {
                        sendToSource()
                    }

                Button("发送给源端") {
                    sendToSource()
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
                .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                Button("派发给执行端 (\(store.duoTargetIds.count))") {
                    let content = draft
                    draft = ""
                    Task {
                        await store.dispatchDuoTargets(content)
                    }
                }
                .buttonStyle(.bordered)
                .disabled(
                    draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        || store.duoTargetIds.isEmpty
                )
            }
            .font(.system(size: 10, weight: .medium))
            .controlSize(.small)
            .padding(10)
            .background(StarryTheme.sidebarBg)
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
        }
        .padding(14)
        .background(StarryTheme.card.opacity(0.65))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(StarryTheme.border))
    }

    private func quickTemplateButton(_ title: String) -> some View {
        Button(title) {
            draft = title
        }
        .buttonStyle(.bordered)
        .controlSize(.small)
        .font(.system(size: 10, weight: .medium))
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
            guiBridgePanel

            HStack(spacing: 8) {
                columnTitle("执行端集合", icon: "person.3")
                Spacer(minLength: 0)
                Menu {
                    let candidates = onlineTargetSlots.filter { !store.duoTargetIds.contains($0.slotId) }
                    if candidates.isEmpty {
                        Text("在线节点都已加入")
                    } else {
                        ForEach(candidates) { slot in
                            Button(slot.label) {
                                store.addDuoTarget(slot.slotId)
                            }
                        }
                    }
                } label: {
                    Text("＋ 添加")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(StarryTheme.accent)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 6)
                        .background(StarryTheme.card)
                        .overlay(Capsule().stroke(StarryTheme.borderStrong))
                        .clipShape(Capsule())
                }
                .menuIndicator(.hidden)
                .menuStyle(.borderlessButton)
                .help("添加在线执行端")
            }

            HStack(spacing: 7) {
                Button("全选") {
                    store.addAllOnlineDuoTargets()
                }
                Button("清空") {
                    store.duoTargetIds.removeAll()
                }
                Spacer(minLength: 0)
                Text("\(store.duoTargetIds.count) 台已加入")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(StarryTheme.textMuted)
            }
            .buttonStyle(.bordered)
            .controlSize(.small)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 8) {
                    guiBridgeTargetsSection

                    if onlineTargetSlots.isEmpty && offlineSelectedTargetSlots.isEmpty {
                        Text("当前没有在线执行端。连接节点后会显示可勾选卡片。")
                            .font(.system(size: 10))
                            .foregroundStyle(StarryTheme.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(StarryTheme.sidebarBg)
                            .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
                    } else {
                        ForEach(onlineTargetSlots) { slot in
                            duoTargetCard(slot)
                        }
                        ForEach(offlineSelectedTargetSlots) { slot in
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

    @ViewBuilder
    private var guiBridgePanel: some View {
        if let coordinator = store.guiBridgeCoordinator {
            EmbeddedGuiBridgePanel(
                store: store,
                coordinator: coordinator,
                manualCopyReply: $manualCopyReply
            )
        } else {
            VStack(alignment: .leading, spacing: 7) {
                Label("本机 GUI Bridge（macOS 辅助功能）", systemImage: "accessibility")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                Text("等待本机 Bridge 配置或 HUB_TOKEN。当前仅允许 loopback Master WebSocket。")
                    .font(.system(size: 10))
                    .foregroundStyle(StarryTheme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(StarryTheme.sidebarBg)
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
        }
    }

    private var guiBridgeTargetsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("GUI 桌面端节点（GUI·AX）", systemImage: "macwindow.on.rectangle")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)
            ForEach(store.guiBridgeTargets) { target in
                guiBridgeTargetCard(target)
            }
        }
        .padding(10)
        .background(StarryTheme.card)
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
    }

    private func guiBridgeTargetCard(_ target: GuiBridgeTargetItem) -> some View {
        let promptIsEmpty = draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 7) {
                Circle()
                    .fill(target.isOnline ? StarryTheme.green : StarryTheme.textMuted)
                    .frame(width: 8, height: 8)
                Text(target.displayName)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(StarryTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                duoPill("GUI·AX", color: StarryTheme.accent)
            }

            Text(target.isOnline ? "在线 · \(target.appProfile)" : "离线 · \(target.appProfile)")
                .font(.system(size: 9, weight: .medium))
                .foregroundStyle(target.isOnline ? StarryTheme.green : StarryTheme.textMuted)

            HStack(spacing: 7) {
                Button("发到 GUI") {
                    let content = draft
                    Task {
                        await store.submitGuiBridgeMessage(
                            bridgeId: target.bridgeId,
                            appProfile: target.appProfile,
                            prompt: content
                        )
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.accent)
                .disabled(!target.isOnline || promptIsEmpty)

                Button("打开软件") {
                    let app = target.appProfile.lowercased() == "chatgpt" ? "codex" : target.appProfile
                    Task {
                        await store.openLocalApp(app, fromDuo: true)
                    }
                }
                .buttonStyle(.bordered)
            }
            .font(.system(size: 9, weight: .medium))
            .controlSize(.small)
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.border))
    }

    private var onlineTargetSlots: [AgentSlot] {
        store.onlineSlots.filter { $0.slotId != store.duoSourceId }
    }

    private var offlineSelectedTargetSlots: [AgentSlot] {
        store.duoTargetIds
            .compactMap { store.slot(for: $0) }
            .filter { !$0.isOnline && $0.slotId != store.duoSourceId }
    }

    private func duoTargetCard(_ slot: AgentSlot) -> some View {
        let selected = store.duoTargetIds.contains(slot.slotId)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 7) {
                Button {
                    if selected {
                        store.removeDuoTarget(slot.slotId)
                    } else {
                        store.addDuoTarget(slot.slotId)
                    }
                } label: {
                    Image(systemName: selected ? "checkmark.square.fill" : "square")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(selected ? StarryTheme.accent : StarryTheme.textMuted)
                }
                .buttonStyle(.plain)
                .help(selected ? "移出执行端集合" : "加入执行端集合")

                Circle()
                    .fill(duoSlotColor(slot))
                    .frame(width: 8, height: 8)
                Text(slot.label)
                    .font(.system(size: 11, weight: .semibold))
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
                Text(slot.isOnline ? slot.statusChinese : "离线")
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(duoSlotColor(slot))
                Spacer(minLength: 0)
            }

            HStack(spacing: 7) {
                Button("看画面") {
                    openRemoteView(for: slot)
                }
                .buttonStyle(.bordered)

            }
            .font(.system(size: 10, weight: .medium))
            .controlSize(.small)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(selected ? StarryTheme.accent.opacity(0.08) : StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(selected ? StarryTheme.accent.opacity(0.55) : StarryTheme.border))
    }

    private func ensureDuoSelection() {
        if store.duoSourceId.isEmpty {
            let candidate = store.onlineSlots.first(where: { $0.slotId == store.defaultPlanner })
                ?? store.onlineSlots.first(where: { $0.role.lowercased() == "planner" })
                ?? store.onlineSlots.first
            if let candidate {
                store.duoSourceId = candidate.slotId
            }
        }
        if !store.duoSourceId.isEmpty {
            store.duoTargetIds.removeAll { $0 == store.duoSourceId }
        }
    }

    private func columnTitle(_ title: String, icon: String) -> some View {
        Label(title, systemImage: icon)
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(StarryTheme.textPrimary)
    }

    private func statusLine(_ title: String, _ value: String) -> some View {
        HStack(spacing: 5) {
            Text(title)
                .font(.system(size: 9, weight: .semibold))
                .foregroundStyle(StarryTheme.textMuted)
            Text(value)
                .font(.system(size: 10))
                .foregroundStyle(StarryTheme.textSecondary)
                .lineLimit(1)
                .truncationMode(.middle)
        }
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

    private func openRemoteView(for slot: AgentSlot) {
        store.selectedSlotId = slot.slotId
        if !slot.tailscaleIp.isEmpty {
            Task {
                await store.openRustDesk(target: slot.tailscaleIp, metaKey: slot.slotId)
            }
        } else {
            store.selectedTab = .remote
        }
    }

    private func sendToSource() {
        let content = draft
        draft = ""
        Task {
            await store.sendDuoToSource(content)
        }
    }
}

private struct EmbeddedGuiBridgePanel: View {
    @ObservedObject var store: WorkbenchStore
    @ObservedObject var coordinator: BridgeCoordinator
    @Binding var manualCopyReply: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("本机 GUI Bridge（macOS 辅助功能）", systemImage: "accessibility")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(StarryTheme.textPrimary)

            HStack(spacing: 7) {
                Circle()
                    .fill(connectionColor)
                    .frame(width: 8, height: 8)
                Text("连接：\(coordinator.connectionState.rawValue)")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(StarryTheme.textSecondary)
                Spacer(minLength: 0)
                Text(coordinator.accessibilityTrusted ? "辅助功能已授权" : "辅助功能未授权")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(coordinator.accessibilityTrusted ? StarryTheme.green : StarryTheme.rose)
            }

            ViewThatFits(in: .horizontal) {
                HStack(spacing: 4) {
                    accessibilityButtons
                }
                VStack(alignment: .leading, spacing: 4) {
                    accessibilityButtons
                }
            }
            .font(.system(size: 9, weight: .medium))
            .controlSize(.small)

            if !coordinator.accessibilityTrusted {
                Text("若之前授权过旧版本，请在系统设置中移除旧条目后再授权当前 App。")
                    .font(.system(size: 9))
                    .foregroundStyle(StarryTheme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let approval = coordinator.pendingApproval {
                pendingApprovalCard(approval)
            }

            if let manualJob = coordinator.manualCopyJob {
                manualCopyCard(manualJob)
            }

            VStack(alignment: .leading, spacing: 3) {
                if let errorCode = coordinator.lastErrorCode {
                    Text("lastErrorCode：\(errorCode.rawValue)")
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(StarryTheme.rose)
                }
                if !coordinator.statusText.isEmpty {
                    Text("状态：\(coordinator.statusText)")
                        .font(.system(size: 9))
                        .foregroundStyle(StarryTheme.textMuted)
                        .lineLimit(2)
                }
            }

            if !store.lastGuiJobMessage.isEmpty {
                Text(store.lastGuiJobMessage)
                    .font(.system(size: 9))
                    .foregroundStyle(StarryTheme.textSecondary)
                    .lineLimit(3)
                    .textSelection(.enabled)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(StarryTheme.sidebarBg)
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(StarryTheme.border))
    }

    @ViewBuilder
    private var accessibilityButtons: some View {
        Button("刷新权限") {
            coordinator.refreshAccessibilityStatus()
        }
        .buttonStyle(.bordered)

        Button("请求授权") {
            _ = coordinator.provider.promptForTrust()
            coordinator.refreshAccessibilityStatus()
        }
        .buttonStyle(.bordered)

        Button("打开辅助功能设置") {
            coordinator.provider.openAccessibilitySettings()
        }
        .buttonStyle(.bordered)
    }

    private func pendingApprovalCard(_ job: GuiJob) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Label("待审批 GUI 任务", systemImage: "exclamationmark.shield.fill")
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(StarryTheme.amber)
            statusLine("目标", job.target.appProfile)
            statusLine("窗口", coordinator.targetWindowTitle)
            Text(promptPreview(job.prompt))
                .font(.system(size: 10))
                .foregroundStyle(StarryTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)

            HStack(spacing: 6) {
                Button("批准发送") {
                    coordinator.approvePending()
                }
                .buttonStyle(.borderedProminent)
                .tint(StarryTheme.green)

                Button("拒绝") {
                    coordinator.rejectPending()
                }
                .buttonStyle(.bordered)

                Button("取消任务") {
                    let jobID = job.jobId
                    coordinator.cancelActive()
                    Task {
                        await store.cancelGuiBridgeJob(jobId: jobID)
                    }
                }
                .buttonStyle(.bordered)
            }
            .font(.system(size: 9, weight: .semibold))
            .controlSize(.small)
        }
        .padding(9)
        .background(StarryTheme.amber.opacity(0.12))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.amber.opacity(0.7), lineWidth: 1.5))
    }

    private func manualCopyCard(_ job: GuiJob) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Label("需要人工复制回复", systemImage: "doc.on.clipboard")
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(StarryTheme.accent)
            Text("任务 \(job.jobId) 未自动识别回复，请粘贴目标软件中的完整回复。")
                .font(.system(size: 9))
                .foregroundStyle(StarryTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            TextField("粘贴人工复制的回复…", text: $manualCopyReply, axis: .vertical)
                .lineLimit(2...5)
                .textFieldStyle(.plain)
                .padding(7)
                .background(StarryTheme.card)
                .overlay(RoundedRectangle(cornerRadius: 7).stroke(StarryTheme.borderStrong))
            Button("提交人工复制回复") {
                let reply = manualCopyReply
                coordinator.submitManualCopyReply(reply)
                if !reply.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    manualCopyReply = ""
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(StarryTheme.accent)
            .font(.system(size: 9, weight: .semibold))
            .controlSize(.small)
        }
        .padding(9)
        .background(StarryTheme.accent.opacity(0.09))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(StarryTheme.accent.opacity(0.55)))
    }

    private var connectionColor: Color {
        switch coordinator.connectionState {
        case .connected:
            return StarryTheme.green
        case .connecting:
            return StarryTheme.amber
        case .failed:
            return StarryTheme.rose
        case .disconnected:
            return StarryTheme.textMuted
        }
    }

    private func statusLine(_ title: String, _ value: String) -> some View {
        HStack(spacing: 5) {
            Text(title)
                .font(.system(size: 9, weight: .semibold))
                .foregroundStyle(StarryTheme.textMuted)
            Text(value.isEmpty ? "未提供" : value)
                .font(.system(size: 10))
                .foregroundStyle(StarryTheme.textSecondary)
                .lineLimit(1)
                .truncationMode(.middle)
        }
    }

    private func promptPreview(_ prompt: String) -> String {
        let limit = 180
        guard prompt.count > limit else {
            return "提示：\(prompt)"
        }
        return "提示：\(prompt.prefix(limit))…（内容过长，已截断）"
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
                        let terminalOutput = stripAnsi(store.ptyBuffers[slot.slotId] ?? "")
                        if terminalOutput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            let isRunning = store.ptyStates[slot.slotId]?.status == "running"
                            VStack(spacing: 10) {
                                if isRunning {
                                    ProgressView()
                                    Text("等待终端输出…")
                                } else {
                                    Text("终端未启动")
                                    Button("启动终端") {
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
                                }
                            }
                            .foregroundStyle(StarryTheme.textSecondary)
                            .frame(maxWidth: .infinity, minHeight: 260)
                        } else {
                            Text(terminalOutput)
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(StarryTheme.terminalText)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(14)
                        }
                        Color.clear.frame(height: 1).id("terminal-output")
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
