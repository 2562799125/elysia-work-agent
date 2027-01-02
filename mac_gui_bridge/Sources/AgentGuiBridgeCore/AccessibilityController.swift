import Foundation

public struct ControllerOutcome: Sendable, Hashable {
    public let status: JobStatus
    public let reply: String
    public let errorCode: BridgeErrorCode?
    public let errorMessage: String

    public init(status: JobStatus, reply: String = "", errorCode: BridgeErrorCode? = nil, errorMessage: String = "") {
        self.status = status; self.reply = reply; self.errorCode = errorCode; self.errorMessage = errorMessage
    }

    public var resultError: BridgeError? {
        guard let errorCode else { return nil }
        return BridgeError(code: errorCode, message: errorMessage)
    }
}

public final class AccessibilityController {
    public let provider: AccessibilityProviding
    private let discovery: TargetDiscovery
    private let pollIntervalNanoseconds: UInt64
    private let stablePollsRequired: Int
    private var cancelRequested = false
    private var activeWindow: AccessibilityElementSnapshot?
    public var onTargetDiscovered: ((DiscoveredTarget) -> Void)?

    public init(provider: AccessibilityProviding, pollIntervalNanoseconds: UInt64 = 100_000_000, stablePollsRequired: Int = 3) {
        self.provider = provider
        self.discovery = TargetDiscovery(provider: provider)
        self.pollIntervalNanoseconds = max(1_000_000, pollIntervalNanoseconds)
        self.stablePollsRequired = max(1, stablePollsRequired)
    }

    public func findUniqueInput(in window: AccessibilityElementSnapshot) throws -> AccessibilityElementSnapshot {
        try findUniqueInput(in: window, roleHints: [])
    }

    public func findUniqueInput(in window: AccessibilityElementSnapshot, roleHints: [String]) throws -> AccessibilityElementSnapshot {
        let allowedRoles = Set(roleHints.map { $0.lowercased() })
        let candidates = provider.findEditableInputs(in: window).filter { element in
            element.isEnabled && element.isVisible && (allowedRoles.isEmpty || allowedRoles.contains(element.role.lowercased()))
        }
        guard candidates.count == 1 else {
            if candidates.isEmpty {
                throw BridgeError(code: .targetWindowNotFound, message: "No editable input control was found")
            }
            throw BridgeError(code: .ambiguousInputControl, message: "Multiple editable input controls were found")
        }
        return candidates[0]
    }

    public func findUniqueSendButton(in window: AccessibilityElementSnapshot) throws -> AccessibilityElementSnapshot {
        try findUniqueSendButton(in: window, roleHints: [])
    }

    public func findUniqueSendButton(in window: AccessibilityElementSnapshot, roleHints: [String]) throws -> AccessibilityElementSnapshot {
        let allowedRoles = Set(roleHints.map { $0.lowercased() })
        let candidates = provider.findSendButtons(in: window).filter { element in
            element.isEnabled && element.isVisible && (allowedRoles.isEmpty || allowedRoles.contains(element.role.lowercased()))
        }
        guard candidates.count == 1 else {
            if candidates.isEmpty {
                throw BridgeError(code: .targetWindowNotFound, message: "No send control was found")
            }
            throw BridgeError(code: .ambiguousSendControl, message: "Multiple send controls were found")
        }
        return candidates[0]
    }

    @discardableResult
    public func fillAndVerifyPrompt(_ prompt: String, in input: AccessibilityElementSnapshot) throws -> String {
        let original = provider.readText(from: input) ?? ""
        _ = original // retained for diagnostics without logging its contents
        guard provider.setText(prompt, in: input) else {
            throw BridgeError(code: .promptVerificationFailed, message: "Accessibility could not set the prompt")
        }
        guard let written = provider.readText(from: input), written == prompt || hashText(written) == hashText(prompt) else {
            throw BridgeError(code: .promptVerificationFailed, message: "Prompt read-back verification failed")
        }
        return hashText(original)
    }

    public func cancel() -> ControllerOutcome {
        cancelRequested = true
        if let window = activeWindow, let stop = provider.findStopButtons(in: window).first {
            _ = provider.pressButton(stop)
        }
        return ControllerOutcome(status: .cancelled, errorCode: .userCancelled, errorMessage: "Cancelled by user")
    }

    public func perform(job: GuiJob, profile: AppProfileConfig) async -> JobResult {
        cancelRequested = false
        do {
            guard provider.isTrusted else {
                throw BridgeError(code: .accessibilityDenied, message: "Accessibility permission has not been granted")
            }
            let target = try discovery.discover(profile: profile)
            activeWindow = target.window
            onTargetDiscovered?(target)
            let input = try findUniqueInput(in: target.window, roleHints: profile.inputRoleHints)
            _ = try fillAndVerifyPrompt(job.prompt, in: input)
            let send = try findUniqueSendButton(in: target.window, roleHints: profile.sendRoleHints)
            guard provider.pressButton(send) else {
                throw BridgeError(code: .unsupported, message: "Accessibility could not press the send control")
            }
            let outcome = await readReply(in: target.window, timeout: job.timeoutSeconds)
            return JobResult(jobId: job.jobId, status: outcome.status, reply: outcome.reply,
                             errorCode: outcome.errorCode, errorMessage: redactSensitive(outcome.errorMessage))
        } catch let error as BridgeError {
            return JobResult(jobId: job.jobId, status: status(for: error.code), errorCode: error.code,
                             errorMessage: redactSensitive(error.message))
        } catch {
            return JobResult(jobId: job.jobId, status: .unsupported, errorCode: .unsupported,
                             errorMessage: "Accessibility operation failed")
        }
    }

    public func readReply(in window: AccessibilityElementSnapshot, timeout: TimeInterval) async -> ControllerOutcome {
        let initial = provider.readReplySnapshot(in: window)
        let baseline = initial?.value ?? ""
        guard initial != nil else {
            return ControllerOutcome(status: .manualCopyRequired, errorCode: .manualCopyRequired,
                                     errorMessage: "Reply cannot be read reliably through Accessibility")
        }
        let deadline = Date().addingTimeInterval(max(0, timeout))
        var latest = baseline
        var lastObserved = baseline
        var stablePolls = 0
        var sawNewText = false
        var sawStopButton = !provider.findStopButtons(in: window).isEmpty

        while Date() < deadline {
            if cancelRequested {
                if let stop = provider.findStopButtons(in: window).first { _ = provider.pressButton(stop) }
                return ControllerOutcome(status: .cancelled, errorCode: .userCancelled, errorMessage: "Cancelled by user")
            }
            guard let snapshot = provider.readReplySnapshot(in: window), let value = snapshot.value else {
                return ControllerOutcome(status: .manualCopyRequired, errorCode: .manualCopyRequired,
                                         errorMessage: "Reply cannot be read reliably through Accessibility")
            }
            latest = value
            if value != baseline { sawNewText = true }
            if value == lastObserved { stablePolls += 1 } else { stablePolls = 0 }
            lastObserved = value
            let hasStopButton = !provider.findStopButtons(in: window).isEmpty
            sawStopButton = sawStopButton || hasStopButton
            if stablePolls >= stablePollsRequired && !hasStopButton {
                if latest.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    if sawStopButton {
                        return ControllerOutcome(status: .failed, errorCode: .replyNotDetected, errorMessage: "Reply text was empty")
                    }
                } else if sawNewText {
                    return ControllerOutcome(status: .succeeded, reply: latest)
                }
            }
            try? await Task.sleep(nanoseconds: pollIntervalNanoseconds)
        }
        if cancelRequested {
            return ControllerOutcome(status: .cancelled, errorCode: .userCancelled, errorMessage: "Cancelled by user")
        }
        if !sawNewText {
            return ControllerOutcome(status: .failed, errorCode: .replyTimeout, errorMessage: "Reply timed out")
        }
        if latest.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return ControllerOutcome(status: .failed, errorCode: .replyNotDetected, errorMessage: "Reply text was empty")
        }
        // A text area that never reaches a stable post-stream state is not a
        // verified success. Preserve the explicit timeout status.
        _ = sawStopButton
        return ControllerOutcome(status: .failed, errorCode: .replyTimeout, errorMessage: "Reply did not reach a stable state")
    }

    private func status(for code: BridgeErrorCode) -> JobStatus {
        switch code {
        case .userCancelled: return .cancelled
        case .unsupported: return .unsupported
        case .manualCopyRequired: return .manualCopyRequired
        default: return .failed
        }
    }
}
