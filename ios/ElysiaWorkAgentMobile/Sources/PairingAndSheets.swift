import AVFoundation
import SwiftUI
import UIKit

// MARK: - Pairing sheet

struct PairingSheet: View {
    @ObservedObject var store: MobileStore
    @Environment(\.dismiss) private var dismiss
    @State private var serverURL = ""
    @State private var hubToken = ""
    @State private var scannerPresented = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    MobileCard {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(MobileAppInfo.displayName)
                                .font(.title3.weight(.bold))
                                .foregroundStyle(MobileTheme.textPrimary)
                            HStack(spacing: 7) {
                                Circle()
                                    .fill(mobileStatusColor(store.connectionState.rawValue))
                                    .frame(width: 8, height: 8)
                                Text(store.connectionState.rawValue)
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(MobileTheme.textSecondary)
                            }
                        }
                    }

                    Button {
                        store.haptic(.medium)
                        scannerPresented = true
                    } label: {
                        Label("扫描配对二维码", systemImage: "qrcode.viewfinder")
                            .font(.headline)
                            .frame(maxWidth: .infinity, minHeight: 58)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(MobileTheme.accent)

                    MobileCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("手动配置")
                                .font(.headline)
                            TextField("http://<Tailscale-IP>:8000", text: $serverURL)
                                .textFieldStyle(.roundedBorder)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                                .keyboardType(.URL)
                            SecureField(store.hasHubToken ? "已保存（留空保留）" : "HUB_TOKEN", text: $hubToken)
                                .textFieldStyle(.roundedBorder)
                            Text("令牌只保存在本机钥匙串，不会在界面中回显。")
                                .font(.caption)
                                .foregroundStyle(MobileTheme.textMuted)
                            Button {
                                let tokenToSave = hubToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && store.hasHubToken
                                    ? KeychainHelper.loadToken()
                                    : hubToken
                                store.savePairing(url: serverURL, token: tokenToSave)
                                store.haptic(.medium)
                                Task {
                                    await store.bootstrap()
                                    dismiss()
                                }
                            } label: {
                                Label("保存并连接", systemImage: "link")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(MobileTheme.accent)
                        }
                    }

                    Button(role: .destructive) {
                        store.clearPairing()
                        store.notifyHaptic(.warning)
                        dismiss()
                    } label: {
                        Label("清除配对信息", systemImage: "trash")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 14)
            }
            .background(MobileTheme.bg)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("配对工作台")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
        .onAppear {
            serverURL = store.serverURL
            hubToken = ""
        }
        .sheet(isPresented: $scannerPresented) {
            QRScannerView(store: store) {
                scannerPresented = false
                dismiss()
            }
            .ignoresSafeArea()
        }
    }
}

// MARK: - QR scanner

struct QRScannerView: UIViewControllerRepresentable {
    let store: MobileStore
    let onFinished: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(store: store, onFinished: onFinished)
    }

    func makeUIViewController(context: Context) -> QRScannerController {
        let controller = QRScannerController()
        controller.onCode = { code in
            context.coordinator.handle(code)
        }
        controller.onClose = onFinished
        return controller
    }

    func updateUIViewController(_ uiViewController: QRScannerController, context: Context) {}

    @MainActor
    final class Coordinator {
        private let store: MobileStore
        private let onFinished: () -> Void
        private var didHandle = false

        init(store: MobileStore, onFinished: @escaping () -> Void) {
            self.store = store
            self.onFinished = onFinished
        }

        func handle(_ code: String) {
            guard !didHandle else { return }
            guard store.applyScannedPairing(code) else { return }
            didHandle = true
            store.notifyHaptic(.success)
            onFinished()
        }
    }
}

final class QRScannerController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    private let messageLabel = UILabel()
    private let closeButton = UIButton(type: .system)
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var session: AVCaptureSession?
    private var didEmitCode = false
    var onCode: ((String) -> Void)?
    var onClose: (() -> Void)?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(MobileTheme.terminalBg)
        messageLabel.textColor = .white
        messageLabel.font = .preferredFont(forTextStyle: .body)
        messageLabel.textAlignment = .center
        messageLabel.numberOfLines = 0
        messageLabel.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(messageLabel)

        closeButton.setTitle("关闭", for: .normal)
        closeButton.setTitleColor(.white, for: .normal)
        closeButton.backgroundColor = UIColor.black.withAlphaComponent(0.45)
        closeButton.layer.cornerRadius = 18
        closeButton.translatesAutoresizingMaskIntoConstraints = false
        closeButton.addTarget(self, action: #selector(closeScanner), for: .touchUpInside)
        view.addSubview(closeButton)
        NSLayoutConstraint.activate([
            messageLabel.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24),
            messageLabel.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -24),
            messageLabel.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            messageLabel.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            closeButton.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 14),
            closeButton.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            closeButton.widthAnchor.constraint(equalToConstant: 68),
            closeButton.heightAnchor.constraint(equalToConstant: 36)
        ])
        beginCameraCheck()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    private func beginCameraCheck() {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            configureSession()
        case .notDetermined:
            messageLabel.text = "正在请求相机权限…"
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                DispatchQueue.main.async {
                    guard let self else { return }
                    if granted { self.configureSession() } else { self.showUnavailable("未获得相机权限，请在系统设置中允许相机访问。") }
                }
            }
        case .denied, .restricted:
            showUnavailable("无法使用相机。请在系统设置中允许相机访问，或使用手动配置。")
        @unknown default:
            showUnavailable("当前设备不支持相机，请使用手动配置。")
        }
    }

    private func configureSession() {
        guard let device = AVCaptureDevice.default(for: .video) else {
            showUnavailable("当前环境没有可用相机。模拟器请使用手动配置。")
            return
        }
        let captureSession = AVCaptureSession()
        guard let input = try? AVCaptureDeviceInput(device: device), captureSession.canAddInput(input) else {
            showUnavailable("相机初始化失败，请使用手动配置。")
            return
        }
        let output = AVCaptureMetadataOutput()
        guard captureSession.canAddOutput(output) else {
            showUnavailable("二维码扫描不可用，请使用手动配置。")
            return
        }
        captureSession.addInput(input)
        captureSession.addOutput(output)
        output.setMetadataObjectsDelegate(self, queue: .main)
        if output.availableMetadataObjectTypes.contains(.qr) {
            output.metadataObjectTypes = [.qr]
        }
        let layer = AVCaptureVideoPreviewLayer(session: captureSession)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.insertSublayer(layer, at: 0)
        previewLayer = layer
        session = captureSession
        messageLabel.text = "将配对二维码放入取景框"
        DispatchQueue.global(qos: .userInitiated).async {
            captureSession.startRunning()
        }
    }

    private func showUnavailable(_ text: String) {
        messageLabel.text = text
        messageLabel.textColor = .white
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput metadataObjects: [AVMetadataObject], from connection: AVCaptureConnection) {
        guard !didEmitCode,
              let object = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              let value = object.stringValue,
              !value.isEmpty else { return }
        didEmitCode = true
        session?.stopRunning()
        onCode?(value)
    }

    @objc private func closeScanner() {
        session?.stopRunning()
        onClose?()
    }
}

// MARK: - Chat list

struct ChatListSheet: View {
    @ObservedObject var store: MobileStore
    @Environment(\.dismiss) private var dismiss
    @State private var quickBrain = "codex"

    var body: some View {
        NavigationStack {
            List {
                Section("快速创建") {
                    Picker("CLI", selection: $quickBrain) {
                        Text("Antigravity CLI (agy)").tag("agy")
                        Text("Codex CLI").tag("codex")
                        Text("Gemini CLI").tag("gemini")
                    }
                    Button {
                        store.haptic(.medium)
                        Task {
                            _ = await store.createChat(brain: quickBrain, workspacePath: store.selectedWorkspace.isEmpty ? nil : store.selectedWorkspace)
                            dismiss()
                        }
                    } label: {
                        Label("＋ 新对话", systemImage: "plus.bubble")
                    }
                    .foregroundStyle(MobileTheme.accent)
                }
                Section("我的对话") {
                    if store.chats.isEmpty {
                        Text("暂无对话")
                            .foregroundStyle(MobileTheme.textSecondary)
                    } else {
                        ForEach(store.chats) { chat in
                            chatRow(chat)
                                .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                    Button(role: .destructive) {
                                        Task { await store.deleteChat(chat) }
                                    } label: {
                                        Label("删除", systemImage: "trash")
                                    }
                                }
                        }
                    }
                }
            }
            .listStyle(.insetGrouped)
            .navigationTitle("对话列表")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private func chatRow(_ chat: MasterChat) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 5) {
                Text(chat.title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(MobileTheme.textPrimary)
                HStack(spacing: 6) {
                    Text(chat.brainLabel)
                    Text("📁 \(workspaceLabel(chat.workspacePath))")
                    Text("\(chat.messageCount) 条")
                }
                .font(.caption)
                .foregroundStyle(MobileTheme.textSecondary)
                Text(formatEpoch(chat.updatedAt ?? chat.createdAt))
                    .font(.caption2)
                    .foregroundStyle(MobileTheme.textMuted)
            }
            Spacer()
            Menu {
                Button("工作区根目录") {
                    Task { await store.bindChatWorkspace(chat, path: "") }
                }
                ForEach(store.workspaces) { workspace in
                    Button(workspace.name) {
                        Task { await store.bindChatWorkspace(chat, path: workspace.path) }
                    }
                }
            } label: {
                Image(systemName: "folder.badge.gearshape")
                    .foregroundStyle(MobileTheme.accent)
                    .padding(6)
            }
            .accessibilityLabel("绑定工作区")
        }
        .contentShape(Rectangle())
        .onTapGesture {
            store.selectChat(chat)
            store.haptic()
            dismiss()
        }
    }
}

// MARK: - Node health

struct NodeHealthSheet: View {
    @ObservedObject var store: MobileStore
    let slot: AgentSlot
    @Environment(\.dismiss) private var dismiss
    @State private var health: SlotHealthResult?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    MobileCard {
                        VStack(alignment: .leading, spacing: 9) {
                            Text(slot.label)
                                .font(.title3.weight(.bold))
                            healthRow("slotId", slot.slotId)
                            healthRow("状态", slot.statusChinese)
                            healthRow("角色", slot.role)
                            healthRow("backend", slot.backend.isEmpty ? "默认" : slot.backend)
                            healthRow("工作区", slot.workspace.isEmpty ? "未绑定" : slot.workspace)
                            if !slot.hostName.isEmpty { healthRow("主机", slot.hostName) }
                            if !slot.tailscaleIp.isEmpty { healthRow("Tailscale", slot.tailscaleIp) }
                        }
                    }
                    if let health {
                        MobileCard {
                            VStack(alignment: .leading, spacing: 7) {
                                HStack {
                                    Image(systemName: health.ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                                        .foregroundStyle(health.ok ? MobileTheme.green : MobileTheme.rose)
                                    Text(health.summary)
                                        .font(.headline)
                                }
                                Text(health.raw)
                                    .font(.caption.monospaced())
                                    .foregroundStyle(MobileTheme.textSecondary)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                    HStack(spacing: 8) {
                        Button {
                            store.haptic(.medium)
                            Task { health = await store.loadSlotHealth(slotId: slot.slotId) }
                        } label: {
                            Label("健康探测", systemImage: "waveform.path.ecg")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(MobileTheme.accent)
                        Button {
                            store.selectedSlotId = slot.slotId
                            store.cliSubMode = .terminal
                            store.selectedTab = .cliDirect
                            store.haptic()
                            dismiss()
                        } label: {
                            Label("打开终端", systemImage: "terminal")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                    if !slot.tailscaleIp.isEmpty {
                        Button {
                            store.openRustDesk(target: slot.tailscaleIp)
                            store.haptic()
                        } label: {
                            Label("RustDesk 连接", systemImage: "rectangle.inset.filled.and.person.filled")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                    MobileCard {
                        VStack(alignment: .leading, spacing: 7) {
                            Text("最近日志")
                                .font(.headline)
                            if slot.logs.isEmpty {
                                Text("暂无日志")
                                    .font(.subheadline)
                                    .foregroundStyle(MobileTheme.textSecondary)
                            } else {
                                ForEach(Array(slot.logs.suffix(8).enumerated()), id: \.offset) { _, line in
                                    Text(line)
                                        .font(.caption.monospaced())
                                        .foregroundStyle(MobileTheme.textSecondary)
                                        .textSelection(.enabled)
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 14)
            }
            .background(MobileTheme.bg)
            .navigationTitle("节点健康")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private func healthRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(MobileTheme.textMuted)
                .frame(width: 75, alignment: .leading)
            Text(value)
                .font(.subheadline.monospaced())
                .foregroundStyle(MobileTheme.textPrimary)
                .textSelection(.enabled)
        }
    }
}
