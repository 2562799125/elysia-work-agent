import Foundation
import Combine

@MainActor
public final class BridgeCoordinator: ObservableObject {
    @Published public private(set) var connectionState: MasterConnectionState = .disconnected
    @Published public private(set) var accessibilityTrusted: Bool
    @Published public private(set) var pendingApproval: GuiJob?
    @Published public private(set) var activeJob: GuiJob?
    @Published public private(set) var currentResult: JobResult?
    @Published public private(set) var manualCopyJob: GuiJob?
    @Published public private(set) var lastErrorCode: BridgeErrorCode?
    @Published public private(set) var statusText: String = "未连接"
    @Published public private(set) var targetApplicationName: String = "—"
    @Published public private(set) var targetWindowTitle: String = "—"

    public let config: BridgeConfig
    public let provider: AccessibilityProviding
    public let connection: MasterConnection
    public let auditLogger: AuditLogger?
    private let controller: AccessibilityController
    private var idempotencyCache: [String: JobResult] = [:]
    private var approval: JobApproval?

    public init(config: BridgeConfig, provider: AccessibilityProviding? = nil, auditLogger: AuditLogger? = nil) {
        self.config = config
        self.provider = provider ?? SystemAccessibilityProvider()
        self.controller = AccessibilityController(provider: self.provider)
        self.connection = MasterConnection(config: config)
        self.auditLogger = auditLogger
        self.accessibilityTrusted = self.provider.isTrusted
        self.controller.onTargetDiscovered = { [weak self] target in
            Task { @MainActor in
                self?.targetApplicationName = target.application.localizedName.isEmpty ? target.actualBundleIdentifier : target.application.localizedName
                self?.targetWindowTitle = target.window.title.isEmpty ? "未命名窗口" : target.window.title
            }
        }
        configureCallbacks()
    }

    public var masterAddress: String { config.masterURL.absoluteString }
    public func handleJob(_ job: GuiJob) { receive(job) }
    public func hasCachedResult(for idempotencyKey: String) -> Bool { idempotencyCache[idempotencyKey] != nil }

    public func start() {
        accessibilityTrusted = provider.isTrusted
        connection.onStateChange = { [weak self] state in
            Task { @MainActor in
                self?.connectionState = state
                self?.statusText = state == .connected ? "已连接（仅 loopback）" : state.rawValue
            }
        }
        Task {
            do { try await connection.connect() }
            catch let error as BridgeError {
                connectionState = .failed; statusText = error.message; lastErrorCode = error.code
            } catch {
                connectionState = .failed; statusText = "Master 连接失败"; lastErrorCode = .unsupported
            }
        }
    }

    public func stop() {
        if activeJob != nil {
            let result = JobResult(jobId: activeJob!.jobId, status: .failed, errorCode: .bridgeShutdown, errorMessage: "Bridge is shutting down")
            currentResult = result
            Task { await connection.sendResult(result) }
        }
        connection.disconnect()
        connectionState = .disconnected
    }

    public func refreshAccessibilityStatus() {
        accessibilityTrusted = provider.isTrusted
    }

    public func approvePending() {
        guard let job = pendingApproval else { return }
        pendingApproval = nil
        approval = JobApproval(jobId: job.jobId)
        Task { await connection.sendApproved(job: job, approvalId: approval!.approvalId) }
        execute(job)
    }

    public func rejectPending(reason: String = "用户拒绝") {
        guard let job = pendingApproval else { return }
        pendingApproval = nil
        let result = JobResult(jobId: job.jobId, status: .cancelled, errorCode: .userRejected, errorMessage: reason)
        currentResult = result; lastErrorCode = .userRejected
        cache(result, for: job)
        auditLogger?.append(event: "gui_job_rejected", metadata: ["job_id": job.jobId, "error_code": BridgeErrorCode.userRejected.rawValue, "reason": reason])
        Task {
            await connection.sendRejected(job: job, reason: reason, errorCode: .userRejected)
            await connection.sendResult(result)
        }
    }

    public func cancelActive() {
        if let job = activeJob {
            let outcome = controller.cancel()
            let result = JobResult(jobId: job.jobId, status: .cancelled, errorCode: outcome.errorCode ?? .userCancelled,
                                   errorMessage: outcome.errorMessage)
            activeJob = nil; currentResult = result; lastErrorCode = result.errorCode
            cache(result, for: job)
            Task { await connection.sendResult(result) }
        } else if let job = pendingApproval {
            pendingApproval = nil
            let result = JobResult(jobId: job.jobId, status: .cancelled, errorCode: .userCancelled, errorMessage: "Cancelled by user")
            currentResult = result; lastErrorCode = .userCancelled; cache(result, for: job)
            Task { await connection.sendResult(result) }
        }
    }

    public func submitManualCopyReply(_ reply: String) {
        guard let job = manualCopyJob else { return }
        let cleaned = reply.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else {
            lastErrorCode = .replyNotDetected
            return
        }
        let result = JobResult(jobId: job.jobId, status: .succeeded, reply: cleaned)
        manualCopyJob = nil; currentResult = result; lastErrorCode = nil
        cache(result, for: job)
        auditLogger?.append(event: "gui_job_succeeded", metadata: ["job_id": job.jobId, "reply_chars": cleaned.count, "reply_hash": hashText(cleaned)])
        Task { await connection.sendResult(result) }
    }

    private func configureCallbacks() {
        connection.onGuiJob = { [weak self] job in Task { @MainActor in self?.receive(job) } }
        connection.onCancelJob = { [weak self] jobId, reason in Task { @MainActor in self?.receiveCancel(jobId: jobId, reason: reason) } }
    }

    private func receive(_ job: GuiJob) {
        if let cached = idempotencyCache[job.idempotencyKey] {
            currentResult = cached
            lastErrorCode = .duplicateJob
            Task { await connection.sendResult(cached) }
            return
        }
        guard job.permissionMode != .turbo else {
            rejectImmediately(job, code: .unsupported, message: "turbo permission mode is forbidden")
            return
        }
        guard connectionState == .connected || connection.state == .connected else {
            rejectImmediately(job, code: .bridgeShutdown, message: "Bridge is not connected")
            return
        }
        guard activeJob == nil && pendingApproval == nil else {
            rejectImmediately(job, code: .bridgeBusy, message: "Bridge already has an active GUI job")
            return
        }
        guard profile(for: job.target.appProfile) != nil else {
            rejectImmediately(job, code: .unsupported, message: "Target app profile is not bound")
            return
        }
        let effectiveMode = job.permissionMode
        Task { await connection.sendJobAccepted(job: job) }
        if effectiveMode == .review || job.requiresUserApproval {
            pendingApproval = job
            statusText = "等待用户批准"
            auditLogger?.append(event: "gui_job_approval_requested", metadata: ["job_id": job.jobId, "prompt_hash": hashText(job.prompt), "prompt_chars": job.prompt.count])
            Task { await connection.sendApprovalRequested(job: job) }
        } else if effectiveMode == .auto && config.allowAutoMode && isLoopbackHost(urlString: config.masterURL.absoluteString) {
            execute(job)
        } else {
            rejectImmediately(job, code: .unsupported, message: "auto mode is disabled by local policy")
        }
    }

    private func execute(_ job: GuiJob) {
        guard let profile = profile(for: job.target.appProfile) else {
            rejectImmediately(job, code: .unsupported, message: "Target app profile is not bound")
            return
        }
        activeJob = job; currentResult = nil; lastErrorCode = nil; statusText = "执行中"
        auditLogger?.append(event: "gui_job_started", metadata: ["job_id": job.jobId, "prompt_hash": hashText(job.prompt), "prompt_chars": job.prompt.count])
        Task {
            await connection.sendStarted(job: job)
            let result = await controller.perform(job: job, profile: profile)
            await MainActor.run { [weak self] in self?.finish(job: job, result: result) }
        }
    }

    private func finish(job: GuiJob, result: JobResult) {
        activeJob = nil; currentResult = result; lastErrorCode = result.errorCode
        cache(result, for: job)
        if result.status == .manualCopyRequired {
            manualCopyJob = job
            statusText = "需要人工复制回复"
        } else {
            statusText = result.status.rawValue
        }
        auditLogger?.append(event: result.status == .succeeded ? "gui_job_succeeded" : "gui_job_failed",
                            metadata: ["job_id": job.jobId, "status": result.status.rawValue,
                                       "error_code": result.errorCode?.rawValue ?? "", "reply_chars": result.reply.count,
                                       "reply_hash": result.reply.isEmpty ? "" : hashText(result.reply)])
        Task { await connection.sendResult(result) }
    }

    private func rejectImmediately(_ job: GuiJob, code: BridgeErrorCode, message: String) {
        let result = JobResult(jobId: job.jobId, status: code == .userCancelled ? .cancelled : (code == .unsupported ? .unsupported : .failed),
                               errorCode: code, errorMessage: message)
        currentResult = result; lastErrorCode = code; statusText = message
        cache(result, for: job)
        Task { await connection.sendResult(result) }
    }

    private func receiveCancel(jobId: String, reason: String?) {
        if activeJob?.jobId == jobId || pendingApproval?.jobId == jobId {
            cancelActive()
        } else if let cached = idempotencyCache.values.first(where: { $0.jobId == jobId }) {
            currentResult = cached
        } else {
            let result = JobResult(jobId: jobId, status: .unsupported, errorCode: .unsupported, errorMessage: reason ?? "Unknown job")
            Task { await connection.sendResult(result) }
        }
    }

    private func profile(for name: String) -> AppProfileConfig? {
        config.appProfiles.first { $0.appProfile.caseInsensitiveCompare(name) == .orderedSame }
    }

    private func cache(_ result: JobResult, for job: GuiJob) {
        idempotencyCache[job.idempotencyKey] = result
    }
}
