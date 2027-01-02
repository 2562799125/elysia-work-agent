import SwiftUI
import AppKit
import AgentGuiBridgeCore

@main
struct AgentGuiBridgeApp: App {
    @StateObject private var coordinator: BridgeCoordinator

    init() {
        let configURL = AgentGuiBridgeApp.configurationURL()
        let config: BridgeConfig
        if let loaded = try? BridgeConfig.load(from: configURL) {
            config = loaded
        } else {
            config = BridgeConfig()
        }
        let auditURL = config.auditLogPath.map { URL(fileURLWithPath: $0) }
        _coordinator = StateObject(wrappedValue: BridgeCoordinator(config: config, auditLogger: auditURL.map(AuditLogger.init(fileURL:))))
    }

    var body: some Scene {
        WindowGroup("Agent GUI Bridge") {
            BridgeView(coordinator: coordinator)
                .frame(minWidth: 620, minHeight: 520)
                .onAppear { coordinator.start() }
                .onDisappear { coordinator.stop() }
        }
        .windowResizability(.contentSize)
    }

    private static func configurationURL() -> URL {
        let environment = ProcessInfo.processInfo.environment
        if let configured = environment["GUI_BRIDGE_CONFIG"], !configured.isEmpty {
            return URL(fileURLWithPath: configured)
        }
        if let index = CommandLine.arguments.firstIndex(of: "--config"), CommandLine.arguments.count > index + 1 {
            return URL(fileURLWithPath: CommandLine.arguments[index + 1])
        }
        return URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent().appendingPathComponent("config.json")
    }
}

private struct BridgeView: View {
    @ObservedObject var coordinator: BridgeCoordinator
    @State private var manualReply = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Agent GUI Bridge v3.00").font(.title2).bold()
            GroupBox("连接与权限") {
                VStack(alignment: .leading, spacing: 7) {
                    Label("Master：\(coordinator.connectionState.rawValue)", systemImage: coordinator.connectionState == .connected ? "checkmark.circle" : "exclamationmark.triangle")
                    Text("地址：\(coordinator.masterAddress)").font(.caption).foregroundStyle(.secondary)
                    HStack {
                        Label(coordinator.accessibilityTrusted ? "辅助功能权限已授予" : "辅助功能权限未授予",
                              systemImage: coordinator.accessibilityTrusted ? "lock.open" : "lock")
                        Spacer()
                        Button("打开辅助功能设置") {
                            coordinator.provider.openAccessibilitySettings()
                        }
                    }
                }
                .padding(4)
            }

            GroupBox("当前任务") {
                VStack(alignment: .leading, spacing: 7) {
                    Text("job_id：\(coordinator.currentResult?.jobId ?? coordinator.activeJob?.jobId ?? coordinator.pendingApproval?.jobId ?? "—")")
                    Text("status：\(coordinator.currentResult?.status.rawValue ?? (coordinator.activeJob == nil ? coordinator.statusText : "running"))")
                    Text("error_code：\(coordinator.lastErrorCode?.rawValue ?? "—")")
                    if let job = coordinator.pendingApproval {
                        Divider()
                        Text("待审批任务").font(.headline)
                        Text("目标应用：\(job.target.appProfile)")
                        Text("账号组：\(job.accountGroupId.map(maskIdentifier) ?? coordinator.config.accountGroupId.map(maskIdentifier) ?? "未设置")")
                        Text("Prompt 预览").font(.subheadline)
                        Text(promptPreview(job.prompt))
                            .font(.body.monospaced())
                            .textSelection(.enabled)
                        HStack {
                            Button("批准发送") { coordinator.approvePending() }.keyboardShortcut(.defaultAction)
                            Button("拒绝", role: .destructive) { coordinator.rejectPending() }
                            Button("取消任务") { coordinator.cancelActive() }
                        }
                    } else if let job = coordinator.activeJob {
                        Text("目标应用：\(coordinator.targetApplicationName == "—" ? job.target.appProfile : coordinator.targetApplicationName)")
                        Text("窗口：\(coordinator.targetWindowTitle)")
                        Button("取消任务") { coordinator.cancelActive() }
                    }
                    if coordinator.manualCopyJob != nil {
                        Divider()
                        Text("目标应用无法可靠读取回复，请人工复制后提交").font(.headline)
                        TextEditor(text: $manualReply)
                            .frame(minHeight: 100)
                            .overlay(RoundedRectangle(cornerRadius: 5).stroke(.secondary))
                        Button("提交人工复制回复") {
                            coordinator.submitManualCopyReply(manualReply)
                            manualReply = ""
                        }
                    }
                }
                .padding(4)
            }
            Spacer()
        }
        .padding(20)
    }

    private func promptPreview(_ prompt: String) -> String {
        let limit = 1200
        guard prompt.count > limit else { return prompt }
        return String(prompt.prefix(limit)) + "\n[已截断，原始 prompt 未写入 GUI 审计日志]"
    }
}
