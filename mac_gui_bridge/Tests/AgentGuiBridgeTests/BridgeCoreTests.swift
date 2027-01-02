import XCTest
@testable import AgentGuiBridgeCore

final class BridgeCoreTests: XCTestCase {
    private func window(_ id: String = "window") -> AccessibilityElementSnapshot {
        AccessibilityElementSnapshot(elementId: id, role: "AXWindow", title: "Target")
    }

    private func input(_ id: String = "input") -> AccessibilityElementSnapshot {
        AccessibilityElementSnapshot(elementId: id, role: "AXTextArea", isEditable: true)
    }

    private func button(_ id: String = "send") -> AccessibilityElementSnapshot {
        AccessibilityElementSnapshot(elementId: id, role: "AXButton", title: "Send")
    }

    func testUniqueInputAndAmbiguousInput() throws {
        let w = window()
        let provider = FakeAccessibilityProvider(editableInputsByWindow: [w.elementId: [input()]])
        XCTAssertEqual(try AccessibilityController(provider: provider).findUniqueInput(in: w).elementId, "input")
        provider.editableInputsByWindow[w.elementId] = [input("a"), input("b")]
        XCTAssertThrowsError(try AccessibilityController(provider: provider).findUniqueInput(in: w)) { error in
            XCTAssertEqual((error as? BridgeError)?.code, .ambiguousInputControl)
        }
    }

    func testUniqueSendButtonAndAmbiguousSendButton() throws {
        let w = window()
        let provider = FakeAccessibilityProvider(sendButtonsByWindow: [w.elementId: [button()]])
        XCTAssertEqual(try AccessibilityController(provider: provider).findUniqueSendButton(in: w).elementId, "send")
        provider.sendButtonsByWindow[w.elementId] = [button("a"), button("b")]
        XCTAssertThrowsError(try AccessibilityController(provider: provider).findUniqueSendButton(in: w)) { error in
            XCTAssertEqual((error as? BridgeError)?.code, .ambiguousSendControl)
        }
    }

    func testPromptVerificationFailureDoesNotSend() throws {
        let w = window()
        let i = input()
        let provider = FakeAccessibilityProvider(editableInputsByWindow: [w.elementId: [i]], setTextSucceeds: true)
        provider.readTextOverrides[i.elementId] = "different"
        XCTAssertThrowsError(try AccessibilityController(provider: provider).fillAndVerifyPrompt("secret prompt", in: i)) { error in
            XCTAssertEqual((error as? BridgeError)?.code, .promptVerificationFailed)
        }
        XCTAssertTrue(provider.pressedElementIds.isEmpty)
    }

    func testStreamingReplyReachesStableEnd() async {
        let w = window()
        let stop = button("stop")
        let snapshots = ["", "partial", "complete", "complete", "complete", "complete"].map {
            AccessibilityElementSnapshot(elementId: UUID().uuidString, role: "AXStaticText", value: $0)
        }
        let provider = FakeAccessibilityProvider(
            stopButtonsSequenceByWindow: [w.elementId: [[stop], [stop], [stop], [], [], []]],
            replySnapshotsByWindow: [w.elementId: snapshots]
        )
        let result = await AccessibilityController(provider: provider, pollIntervalNanoseconds: 1_000_000, stablePollsRequired: 2)
            .readReply(in: w, timeout: 0.5)
        XCTAssertEqual(result.status, .succeeded)
        XCTAssertEqual(result.reply, "complete")
    }

    func testReplyTimeout() async {
        let w = window()
        let provider = FakeAccessibilityProvider(
            stopButtonsByWindow: [w.elementId: [button("stop")]],
            replySnapshotsByWindow: [w.elementId: [AccessibilityElementSnapshot(role: "AXStaticText", value: "")]]
        )
        let result = await AccessibilityController(provider: provider, pollIntervalNanoseconds: 1_000_000).readReply(in: w, timeout: 0.02)
        XCTAssertEqual(result.errorCode, .replyTimeout)
    }

    func testCancelPressesStopAndReturnsUserCancelled() async {
        let w = window()
        let stop = button("stop")
        let provider = FakeAccessibilityProvider(stopButtonsByWindow: [w.elementId: [stop]],
                                                 replySnapshotsByWindow: [w.elementId: [AccessibilityElementSnapshot(role: "AXStaticText", value: "")]])
        let controller = AccessibilityController(provider: provider, pollIntervalNanoseconds: 10_000_000)
        let task = Task { await controller.readReply(in: w, timeout: 2) }
        try? await Task.sleep(nanoseconds: 20_000_000)
        _ = controller.cancel()
        let result = await task.value
        XCTAssertEqual(result.errorCode, .userCancelled)
        XCTAssertTrue(provider.pressedElementIds.contains("stop"))
    }

    func testEmptyReplyAndManualCopyAreExplicitFailures() async {
        let w = window()
        let stop = button("stop")
        let empty = FakeAccessibilityProvider(
            stopButtonsSequenceByWindow: [w.elementId: [[stop], [stop], [], []]],
            replySnapshotsByWindow: [w.elementId: [AccessibilityElementSnapshot(role: "AXStaticText", value: ""), AccessibilityElementSnapshot(role: "AXStaticText", value: "")]]
        )
        let emptyResult = await AccessibilityController(provider: empty, pollIntervalNanoseconds: 1_000_000, stablePollsRequired: 1).readReply(in: w, timeout: 0.2)
        XCTAssertEqual(emptyResult.errorCode, .replyNotDetected)
        let unreadable = FakeAccessibilityProvider()
        let manualResult = await AccessibilityController(provider: unreadable).readReply(in: w, timeout: 0.01)
        XCTAssertEqual(manualResult.status, .manualCopyRequired)
        XCTAssertNotEqual(manualResult.status, .succeeded)
    }

    @MainActor
    func testDuplicateIdempotencyDoesNotAcceptSecondJob() {
        let config = BridgeConfig(appProfiles: [AppProfileConfig(appProfile: "chatgpt")])
        let coordinator = BridgeCoordinator(config: config, provider: FakeAccessibilityProvider())
        let job = GuiJob(jobId: "job-1", bridgeId: config.bridgeId, target: GuiTarget(appProfile: "chatgpt"), prompt: "x", permissionMode: .turbo, idempotencyKey: "same")
        coordinator.handleJob(job)
        XCTAssertTrue(coordinator.hasCachedResult(for: "same"))
        coordinator.handleJob(GuiJob(jobId: "job-2", bridgeId: config.bridgeId, target: GuiTarget(appProfile: "chatgpt"), prompt: "x", permissionMode: .turbo, idempotencyKey: "same"))
        XCTAssertEqual(coordinator.lastErrorCode, .duplicateJob)
    }

    func testLoopbackAndTurboPolicy() throws {
        XCTAssertTrue(isLoopbackHost(urlString: "ws://127.0.0.1:8765/ws/gui-bridge"))
        XCTAssertTrue(isLoopbackHost(urlString: "ws://localhost:8765"))
        XCTAssertTrue(isLoopbackHost(urlString: "ws://[::1]:8765"))
        XCTAssertFalse(isLoopbackHost(urlString: "ws://192.168.1.10:8765"))
        XCTAssertFalse(isLoopbackHost(urlString: "ws://localhost.evil.example"))
        XCTAssertThrowsError(try BridgeConfig(masterURL: "ws://10.0.0.1:1"))
        let config = BridgeConfig(defaultPermissionMode: .review)
        XCTAssertEqual(config.defaultPermissionMode, .review)
        XCTAssertFalse(config.allowAutoMode)
    }

    func testDeduplicatedProfilesMergesSharedBundleId() {
        let chatgpt = AppProfileConfig(appProfile: "chatgpt", bundleIdentifiers: ["com.openai.codex"])
        let codex = AppProfileConfig(appProfile: "codex", bundleIdentifiers: ["com.openai.codex"])
        let antigravity = AppProfileConfig(appProfile: "antigravity", bundleIdentifiers: ["com.google.antigravity"])

        for profiles in [[chatgpt, codex, antigravity], [antigravity, codex, chatgpt]] {
            let deduplicated = BridgeConfig.deduplicatedProfiles(profiles)
            XCTAssertEqual(deduplicated.map(\.appProfile), ["codex", "antigravity"])
        }
    }

    func testRedactionAndAuditDoNotLeakCredentialsOrPrompt() throws {
        let token = "sk-live-very-secret"
        let prompt = "完整的私密 prompt 不应出现在审计文件"
        let redacted = redactSensitive("Authorization: Bearer abc123 TOKEN=xyz \(token)")
        XCTAssertFalse(redacted.contains("abc123")); XCTAssertFalse(redacted.contains("xyz")); XCTAssertFalse(redacted.contains(token))
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("bridge-audit-\(UUID().uuidString).jsonl")
        let logger = AuditLogger(fileURL: url)
        XCTAssertTrue(logger.append(event: "test", metadata: ["prompt": prompt, "error_message": "Bearer abc123 TOKEN=xyz", "prompt_hash": hashText(prompt), "prompt_chars": prompt.count]))
        let content = try String(contentsOf: url)
        XCTAssertFalse(content.contains(prompt)); XCTAssertFalse(content.contains("abc123")); XCTAssertFalse(content.contains("xyz")); XCTAssertFalse(content.contains(token))
        try? FileManager.default.removeItem(at: url)
    }
}
