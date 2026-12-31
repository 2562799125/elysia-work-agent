import SwiftUI
import UIKit

// MARK: - Review

struct ReviewView: View {
    @ObservedObject var store: MobileStore
    @State private var feedback: [String: String] = [:]
    @State private var diffSlotID = ""
    @State private var expandedPipelineIDs: Set<String> = []

    private var onlineSlots: [AgentSlot] {
        store.slots.filter(\.isOnline)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    reviewSectionHeader("待审批", count: store.approvals.count, icon: "checkmark.shield")
                    if store.approvals.isEmpty {
                        emptyReviewCard("当前没有待审批任务", icon: "checkmark.circle")
                    } else {
                        ForEach(store.approvals) { approval in
                            approvalCard(approval)
                        }
                    }

                    reviewSectionHeader("代码 Diff", count: nil, icon: "doc.text.magnifyingglass")
                    diffCard

                    reviewSectionHeader("最近流水线", count: min(store.pipelines.count, 15), icon: "arrow.triangle.branch")
                    if store.pipelines.isEmpty {
                        emptyReviewCard("还没有流水线记录", icon: "clock")
                    } else {
                        ForEach(Array(store.pipelines.prefix(15))) { pipeline in
                            pipelineCard(pipeline)
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 14)
            }
            .background(MobileTheme.bg)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("审查")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        Task { await store.refreshAll() }
                        store.haptic()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
            }
        }
        .onAppear {
            if diffSlotID.isEmpty {
                diffSlotID = onlineSlots.first?.slotId ?? ""
            }
        }
    }

    private func reviewSectionHeader(_ title: String, count: Int?, icon: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon)
                .foregroundStyle(MobileTheme.accent)
            Text(title)
                .font(.title3.weight(.bold))
                .foregroundStyle(MobileTheme.textPrimary)
            if let count {
                mobilePill("\(count)", color: count > 0 ? MobileTheme.accent : MobileTheme.textMuted, fill: count > 0 ? MobileTheme.accentSoft : nil)
            }
            Spacer()
        }
    }

    private func emptyReviewCard(_ text: String, icon: String) -> some View {
        MobileCard {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.title3)
                    .foregroundStyle(MobileTheme.green)
                Text(text)
                    .font(.subheadline)
                    .foregroundStyle(MobileTheme.textSecondary)
                Spacer()
            }
        }
    }

    private func approvalCard(_ approval: ApprovalItem) -> some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(approval.subtaskTitle.isEmpty ? "待审批变更" : approval.subtaskTitle)
                            .font(.headline)
                            .foregroundStyle(MobileTheme.textPrimary)
                        Text("阶段 \(approval.kind.isEmpty ? "审批" : approval.kind) · 子任务 \(approval.subtaskId)")
                            .font(.caption)
                            .foregroundStyle(MobileTheme.textSecondary)
                    }
                    Spacer()
                    mobilePill(approval.risk.isEmpty ? "待处理" : approval.risk, color: MobileTheme.amber, fill: MobileTheme.amberSoft, icon: "exclamationmark.shield")
                }
                if !approval.reason.isEmpty {
                    Text(approval.reason)
                        .font(.subheadline)
                        .foregroundStyle(MobileTheme.textSecondary)
                }
                if !approval.files.isEmpty {
                    Text(approval.files.joined(separator: " · "))
                        .font(.caption.monospaced())
                        .foregroundStyle(MobileTheme.textMuted)
                        .lineLimit(2)
                }
                TextField("可选反馈", text: Binding(
                    get: { feedback[approval.subtaskId, default: ""] },
                    set: { feedback[approval.subtaskId] = $0 }
                ), axis: .vertical)
                .lineLimit(1...3)
                .textFieldStyle(.roundedBorder)
                HStack(spacing: 10) {
                    Button {
                        store.haptic(.medium)
                        Task { await store.resolveApproval(subtaskId: approval.subtaskId, decision: "approve", feedback: feedback[approval.subtaskId, default: ""]) }
                    } label: {
                        Label("同意", systemImage: "checkmark")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.green)
                    Button {
                        store.notifyHaptic(.warning)
                        Task { await store.resolveApproval(subtaskId: approval.subtaskId, decision: "reject", feedback: feedback[approval.subtaskId, default: ""]) }
                    } label: {
                        Label("拒绝", systemImage: "xmark")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .tint(MobileTheme.rose)
                }
            }
        }
    }

    private var diffCard: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Picker("节点", selection: $diffSlotID) {
                        if onlineSlots.isEmpty {
                            Text("暂无在线节点").tag("")
                        }
                        ForEach(onlineSlots) { slot in
                            Text(slot.label).tag(slot.slotId)
                        }
                    }
                    .pickerStyle(.menu)
                    .tint(MobileTheme.accent)
                    Button {
                        guard !diffSlotID.isEmpty else { return }
                        store.haptic()
                        Task { await store.loadDiff(slotId: diffSlotID) }
                    } label: {
                        Label("拉取 Diff", systemImage: "arrow.down.doc")
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)
                }
                if let diffSlotID = store.diffSlotId, !diffSlotID.isEmpty {
                    Text("节点 \(diffSlotID)")
                        .font(.caption)
                        .foregroundStyle(MobileTheme.textMuted)
                }
                if store.diffLines.isEmpty {
                    Text("选择在线节点后拉取统一 Diff。")
                        .font(.subheadline)
                        .foregroundStyle(MobileTheme.textSecondary)
                        .padding(.vertical, 12)
                } else {
                    ScrollView([.vertical, .horizontal]) {
                        LazyVStack(alignment: .leading, spacing: 0) {
                            ForEach(store.diffLines) { line in
                                Text(line.text.isEmpty ? " " : line.text)
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(diffForeground(line.kind))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 4)
                                    .background(diffBackground(line.kind))
                            }
                        }
                    }
                    .frame(maxHeight: 360)
                    .background(MobileTheme.sidebarBg, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }
        }
    }

    private func diffForeground(_ kind: DiffLine.Kind) -> Color {
        switch kind {
        case .addition: return MobileTheme.green
        case .deletion: return MobileTheme.rose
        case .hunk: return MobileTheme.accent
        case .header, .metadata: return MobileTheme.textSecondary
        case .context: return MobileTheme.textPrimary
        }
    }

    private func diffBackground(_ kind: DiffLine.Kind) -> Color {
        switch kind {
        case .addition: return MobileTheme.greenSoft
        case .deletion: return MobileTheme.roseSoft
        case .hunk: return MobileTheme.accentSoft
        default: return .clear
        }
    }

    private func pipelineCard(_ pipeline: PipelineItem) -> some View {
        let expanded = Binding(
            get: { expandedPipelineIDs.contains(pipeline.id) },
            set: { value in
                if value { expandedPipelineIDs.insert(pipeline.id) } else { expandedPipelineIDs.remove(pipeline.id) }
            }
        )
        return MobileCard {
            DisclosureGroup(isExpanded: expanded) {
                VStack(alignment: .leading, spacing: 6) {
                    if !pipeline.plannerSlot.isEmpty { Text("规划端 · \(pipeline.plannerSlot)") }
                    if !pipeline.coderSlot.isEmpty { Text("执行端 · \(pipeline.coderSlot)") }
                    Text("子任务 \(pipeline.subtaskCount) 个")
                }
                .font(.caption)
                .foregroundStyle(MobileTheme.textSecondary)
                .padding(.top, 8)
            } label: {
                HStack(spacing: 9) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(pipeline.requirement.isEmpty ? "未命名流水线" : pipeline.requirement)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(MobileTheme.textPrimary)
                            .lineLimit(2)
                        Text(formatEpoch(pipeline.updatedAt ?? pipeline.createdAt))
                            .font(.caption2)
                            .foregroundStyle(MobileTheme.textMuted)
                    }
                    Spacer()
                    mobilePill(pipeline.status, color: mobileStatusColor(pipeline.status), fill: mobileStatusFill(pipeline.status))
                }
            }
        }
    }
}

// MARK: - Duo

struct DuoMobileView: View {
    @ObservedObject var store: MobileStore
    @State private var prompt = ""

    private var onlineSlots: [AgentSlot] {
        store.slots.filter(\.isOnline)
    }

    private var sourceSlot: AgentSlot? {
        store.slots.first(where: { $0.slotId == store.duoSourceId })
    }

    private var targetSlots: [AgentSlot] {
        store.duoTargetIds.compactMap { id in store.slots.first(where: { $0.slotId == id }) }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 15) {
                    sourceCard
                    targetSection
                    duoComposer
                    duoEventStream
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 14)
            }
            .background(MobileTheme.bg)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("双端")
            .navigationBarTitleDisplayMode(.inline)
        }
        .onAppear {
            if store.duoSourceId.isEmpty {
                store.duoSourceId = onlineSlots.first?.slotId ?? ""
            }
        }
    }

    private var sourceCard: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                Text("发起端桌面端")
                    .font(.headline)
                    .foregroundStyle(MobileTheme.textPrimary)
                HStack(spacing: 8) {
                    Picker("源端", selection: $store.duoSourceId) {
                        if onlineSlots.isEmpty { Text("暂无在线节点").tag("") }
                        ForEach(onlineSlots) { slot in
                            Text(slot.label).tag(slot.slotId)
                        }
                    }
                    .pickerStyle(.menu)
                    .tint(MobileTheme.accent)
                    if let sourceSlot {
                        mobilePill(sourceSlot.statusChinese, color: mobileStatusColor(sourceSlot.status), fill: mobileStatusFill(sourceSlot.status), icon: "circle.fill")
                    }
                }
                Text("用于跨桌面端 Agent（MCP 桌面端 / 节点通道）协同派发")
                    .font(.caption)
                    .foregroundStyle(MobileTheme.textSecondary)
            }
        }
        .onChange(of: store.duoSourceId) { _, _ in store.haptic() }
    }

    private var targetSection: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Text("执行端集合")
                    .font(.headline)
                Spacer()
                Menu {
                    ForEach(onlineSlots.filter { !store.duoTargetIds.contains($0.slotId) }) { slot in
                        Button(slot.label) {
                            store.duoTargetIds.append(slot.slotId)
                            store.haptic()
                        }
                    }
                    if onlineSlots.allSatisfy({ store.duoTargetIds.contains($0.slotId) }) {
                        Text("没有可添加节点")
                    }
                } label: {
                    Label("添加节点", systemImage: "plus")
                        .font(.subheadline.weight(.semibold))
                }
                .foregroundStyle(MobileTheme.accent)
                Button("全部加入") {
                    store.duoTargetIds = onlineSlots.map(\.slotId).filter { $0 != store.duoSourceId }
                    store.haptic(.medium)
                }
                .font(.caption.weight(.semibold))
                .buttonStyle(.bordered)
            }
            if targetSlots.isEmpty {
                MobileCard {
                    Text("从右上角添加执行节点，或一键加入全部在线节点。")
                        .font(.subheadline)
                        .foregroundStyle(MobileTheme.textSecondary)
                }
            } else {
                ForEach(targetSlots) { slot in
                    targetCard(slot)
                }
            }
        }
    }

    private func targetCard(_ slot: AgentSlot) -> some View {
        MobileCard {
            HStack(spacing: 10) {
                Circle()
                    .fill(mobileStatusColor(slot.status))
                    .frame(width: 9, height: 9)
                VStack(alignment: .leading, spacing: 3) {
                    Text(slot.label)
                        .font(.subheadline.weight(.semibold))
                    Text("\(slot.role) · \(slot.backend.isEmpty ? "默认 backend" : slot.backend)")
                        .font(.caption)
                        .foregroundStyle(MobileTheme.textSecondary)
                }
                Spacer()
                HStack(spacing: 6) {
                    Button("看画面") {
                        store.haptic()
                        if !slot.tailscaleIp.isEmpty {
                            store.openRustDesk(target: slot.tailscaleIp)
                        } else {
                            store.selectedTab = .remote
                            store.showToast("该节点没有 Tailscale IP，请在远程页使用 ID 连接", isError: true)
                        }
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                    Button("进终端") {
                        store.selectedSlotId = slot.slotId
                        store.cliSubMode = .terminal
                        store.selectedTab = .cliDirect
                        store.haptic(.medium)
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)
                    Button {
                        store.duoTargetIds.removeAll { $0 == slot.slotId }
                        store.haptic()
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(MobileTheme.rose)
                    }
                    .accessibilityLabel("移除节点")
                }
            }
        }
    }

    private var duoComposer: some View {
        MobileCard {
            VStack(spacing: 9) {
                TextField("输入协同任务…", text: $prompt, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
                HStack(spacing: 9) {
                    Button {
                        let value = prompt
                        prompt = ""
                        store.haptic(.medium)
                        Task { await store.sendDuoToSource(value) }
                    } label: {
                        Label("发给源端", systemImage: "arrow.up.right")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .tint(MobileTheme.accent)
                    Button {
                        let value = prompt
                        prompt = ""
                        store.haptic(.medium)
                        Task { await store.dispatchDuoTargets(value) }
                    } label: {
                        Label("并发派发 (\(store.duoTargetIds.count))", systemImage: "arrow.triangle.branch")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)
                }
            }
        }
    }

    private var duoEventStream: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("实时事件")
                .font(.headline)
            if store.duoEvents.isEmpty {
                Text("等待双端事件…")
                    .font(.subheadline)
                    .foregroundStyle(MobileTheme.textSecondary)
            } else {
                ForEach(store.duoEvents.suffix(30).reversed()) { event in
                    HStack(alignment: .top, spacing: 8) {
                        Circle()
                            .fill(event.isError ? MobileTheme.rose : MobileTheme.green)
                            .frame(width: 7, height: 7)
                            .padding(.top, 5)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(event.text)
                                .font(.subheadline)
                                .foregroundStyle(event.isError ? MobileTheme.rose : MobileTheme.textPrimary)
                            Text("\(event.source) · \(formatEpoch(event.ts))")
                                .font(.caption2)
                                .foregroundStyle(MobileTheme.textMuted)
                        }
                    }
                    .padding(.vertical, 5)
                }
            }
        }
    }
}

// MARK: - Remote

struct RemoteMobileView: View {
    @ObservedObject var store: MobileStore
    @State private var customName = ""
    @State private var customTarget = ""

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 15) {
                    remoteStatusCard
                    customPeerCard
                    Text("远程节点")
                        .font(.title3.weight(.bold))
                    ForEach(store.remoteInfo.peers) { peer in
                        RemotePeerCard(
                            store: store,
                            title: peer.hostName,
                            slotID: peer.slotId,
                            target: peer.tailscaleIp,
                            online: peer.online,
                            relay: peer.relay,
                            direct: peer.direct,
                            backupKey: peer.slotId.isEmpty ? peer.id : peer.slotId,
                            isCustom: false,
                            customID: nil
                        )
                    }
                    ForEach(store.customPeers) { peer in
                        RemotePeerCard(
                            store: store,
                            title: peer.name,
                            slotID: "自定义节点",
                            target: peer.target,
                            online: store.remoteProbes[peer.target]?.reachable ?? false,
                            relay: store.remoteProbes[peer.target]?.route ?? "",
                            direct: store.remoteProbes[peer.target]?.direct,
                            backupKey: peer.id,
                            isCustom: true,
                            customID: peer.id
                        )
                    }
                    if store.remoteInfo.peers.isEmpty && store.customPeers.isEmpty {
                        MobileCard {
                            Text("还没有远程节点。请先检测工作台，或添加自定义节点。")
                                .font(.subheadline)
                                .foregroundStyle(MobileTheme.textSecondary)
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 14)
            }
            .background(MobileTheme.bg)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("远程")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        Task { await store.loadRemoteInfo() }
                        store.haptic()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
            }
        }
    }

    private var remoteStatusCard: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Tailscale / RustDesk")
                            .font(.headline)
                        Text(store.remoteInfo.localRustdeskRunning ? "RustDesk 正在运行" : "RustDesk 状态待检测")
                            .font(.caption)
                            .foregroundStyle(MobileTheme.textSecondary)
                    }
                    Spacer()
                    mobilePill(store.remoteInfo.rustdeskInstalled ? "已安装" : "未确认", color: store.remoteInfo.rustdeskInstalled ? MobileTheme.green : MobileTheme.amber, fill: store.remoteInfo.rustdeskInstalled ? MobileTheme.greenSoft : MobileTheme.amberSoft)
                }
                if !store.remoteInfo.macTailscaleIp.isEmpty {
                    mobilePill("Mac IP · \(store.remoteInfo.macTailscaleIp)", color: MobileTheme.accent, fill: MobileTheme.accentSoft, icon: "network")
                }
                Button {
                    store.haptic(.medium)
                    Task { await store.probeAllRemote() }
                } label: {
                    Label("检测全部 (21118)", systemImage: "waveform.path.ecg")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(MobileTheme.accent)
                Text("黑边可在 RustDesk 顶部「显示」切为「自适应窗口」；手机需登录同一 Tailscale 账号并安装 RustDesk App。")
                    .font(.caption)
                    .foregroundStyle(MobileTheme.textSecondary)
            }
        }
    }

    private var customPeerCard: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 9) {
                Text("添加自定义节点")
                    .font(.headline)
                HStack(spacing: 8) {
                    TextField("名称", text: $customName)
                        .textFieldStyle(.roundedBorder)
                    TextField("Tailscale IP 或 RustDesk ID", text: $customTarget)
                        .textFieldStyle(.roundedBorder)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Button("添加") {
                        store.addCustomPeer(name: customName, target: customTarget)
                        customName = ""
                        customTarget = ""
                        store.haptic(.medium)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)
                }
            }
        }
    }
}

private struct RemotePeerCard: View {
    @ObservedObject var store: MobileStore
    let title: String
    let slotID: String
    let target: String
    let online: Bool
    let relay: String
    let direct: Bool?
    let backupKey: String
    let isCustom: Bool
    let customID: String?
    @State private var backupDraft = ""

    private var probe: RemoteProbeResult? {
        store.remoteProbes[target]
    }

    private var rustDeskTarget: String {
        let candidate = backupDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        return isValidRustDeskID(candidate) ? candidate : target
    }

    var body: some View {
        MobileCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 7) {
                            Circle()
                                .fill(online ? MobileTheme.green : MobileTheme.textMuted)
                                .frame(width: 8, height: 8)
                            Text(title)
                                .font(.headline)
                        }
                        Text(slotID)
                            .font(.caption)
                            .foregroundStyle(MobileTheme.textSecondary)
                    }
                    Spacer()
                    mobilePill(online ? "在线" : "离线", color: online ? MobileTheme.green : MobileTheme.textMuted, fill: online ? MobileTheme.greenSoft : MobileTheme.sidebarBg)
                    mobilePill("21118", color: MobileTheme.accent, fill: MobileTheme.accentSoft)
                }
                HStack(spacing: 7) {
                    mobilePill(direct == true ? "直连" : (relay.isEmpty ? "待检测" : "DERP(\(relay))"), color: direct == true ? MobileTheme.green : MobileTheme.amber, fill: direct == true ? MobileTheme.greenSoft : MobileTheme.amberSoft, icon: "network")
                    if let probe {
                        mobilePill("\(probe.latencyMs ?? probe.tcpMs ?? 0) ms", color: probe.reachable ? MobileTheme.green : MobileTheme.rose, fill: probe.reachable ? MobileTheme.greenSoft : MobileTheme.roseSoft)
                    }
                    if !target.isEmpty {
                        Text(target)
                            .font(.caption.monospaced())
                            .foregroundStyle(MobileTheme.textMuted)
                            .lineLimit(1)
                    }
                }
                HStack(spacing: 8) {
                    TextField("备用 RustDesk ID（6–15 位）", text: $backupDraft)
                        .keyboardType(.numberPad)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit {
                            store.setBackupRustDeskID(backupDraft, for: backupKey)
                        }
                    Button("保存") {
                        store.setBackupRustDeskID(backupDraft, for: backupKey)
                        store.haptic()
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                }
                HStack(spacing: 8) {
                    Button("打开 RustDesk") {
                        store.haptic()
                        store.openRustDesk(target: rustDeskTarget)
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)
                    Button("用 ID 连接") {
                        guard isValidRustDeskID(backupDraft) else {
                            store.showToast("请输入 6–15 位 RustDesk ID", isError: true)
                            return
                        }
                        store.haptic()
                        store.openRustDesk(target: backupDraft)
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                    Button("复制 IP", systemImage: "doc.on.doc") {
                        UIPasteboard.general.string = target
                        store.showToast("已复制地址")
                        store.haptic()
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                    Button("检测延迟", systemImage: "speedometer") {
                        store.haptic()
                        Task { await store.probeRemote(host: target) }
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                }
                if isCustom, let customID {
                    Button(role: .destructive) {
                        store.removeCustomPeer(id: customID)
                        store.haptic()
                    } label: {
                        Label("删除自定义节点", systemImage: "trash")
                            .font(.caption.weight(.semibold))
                    }
                }
            }
        }
        .onAppear {
            backupDraft = store.backupRustDeskIDs[backupKey] ?? ""
        }
    }
}
