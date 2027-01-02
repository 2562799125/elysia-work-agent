import Foundation

public enum MasterConnectionState: String, Sendable { case disconnected, connecting, connected, failed }

public final class MasterConnection: NSObject, @unchecked Sendable {
    public let config: BridgeConfig
    public private(set) var state: MasterConnectionState = .disconnected
    public var onStateChange: ((MasterConnectionState) -> Void)?
    public var onGuiJob: ((GuiJob) -> Void)?
    public var onCancelJob: ((String, String?) -> Void)?
    public var onEnvelope: ((BridgeEnvelope) -> Void)?

    private var task: URLSessionWebSocketTask?
    private var session: URLSession!
    private var receiveTask: Task<Void, Never>?
    private var heartbeatTask: Task<Void, Never>?
    private var shouldReconnect = false
    private var reconnectTask: Task<Void, Never>?
    private var reconnectAttempt = 0
    private let reconnectBackoffSeconds: [UInt64] = [2, 5, 10, 20, 30]
    private let stateLock = NSLock()

    public init(config: BridgeConfig) {
        self.config = config
        super.init()
        self.session = URLSession(configuration: .default, delegate: nil, delegateQueue: nil)
    }

    public func connect() async throws {
        guard isLoopbackHost(urlString: config.masterURL.absoluteString) else {
            throw BridgeError(code: .unsupported, message: "Non-loopback Master URL rejected")
        }

        receiveTask?.cancel()
        heartbeatTask?.cancel()
        task?.cancel(with: .goingAway, reason: nil)
        receiveTask = nil
        heartbeatTask = nil
        task = nil

        updateState(.connecting)
        var request = URLRequest(url: config.masterURL)
        request.setValue("Bearer \(config.hubToken)", forHTTPHeaderField: "Authorization")
        let socket = session.webSocketTask(with: request)
        task = socket
        socket.resume()

        do {
            try await sendRegister()
        } catch {
            socket.cancel(with: .goingAway, reason: nil)
            if task === socket {
                task = nil
            }
            updateState(.failed)
            throw error
        }

        let pendingReconnect = markConnectionEstablished()
        pendingReconnect?.cancel()

        receiveTask?.cancel()
        heartbeatTask?.cancel()
        updateState(.connected)
        receiveTask = Task { [weak self] in await self?.receiveLoop() }
        heartbeatTask = Task { [weak self] in await self?.heartbeatLoop() }
    }

    public func disconnect() {
        stateLock.lock()
        shouldReconnect = false
        reconnectAttempt = 0
        let pendingReconnect = reconnectTask
        reconnectTask = nil
        stateLock.unlock()
        pendingReconnect?.cancel()

        receiveTask?.cancel(); heartbeatTask?.cancel()
        task?.cancel(with: .goingAway, reason: nil)
        receiveTask = nil
        heartbeatTask = nil
        task = nil
        updateState(.disconnected)
    }

    public func send(type: String, payload: [String: JSONValue]) async throws {
        guard let task else { throw BridgeError(code: .bridgeShutdown, message: "Master connection is not active") }
        let envelope = BridgeEnvelope(type: type, payload: payload)
        let data = try envelope.encodedData()
        guard let text = String(data: data, encoding: .utf8) else { throw BridgeError(code: .unsupported, message: "Could not encode message") }
        try await task.send(.string(text))
    }

    public func sendJobAccepted(job: GuiJob, queuePosition: Int = 0) async {
        try? await send(type: "job_accepted", payload: ["job_id": .string(job.jobId), "bridge_id": .string(config.bridgeId), "queue_position": .number(Double(queuePosition))])
    }

    public func sendApprovalRequested(job: GuiJob) async {
        try? await send(type: "job_approval_requested", payload: [
            "job_id": .string(job.jobId), "bridge_id": .string(config.bridgeId),
            "prompt_hash": .string(hashText(job.prompt)), "prompt_chars": .number(Double(job.prompt.count)),
            "target": .object(["app_profile": .string(job.target.appProfile)])
        ])
    }

    public func sendApproved(job: GuiJob, approvalId: String) async {
        try? await send(type: "job_approved", payload: ["job_id": .string(job.jobId), "approval_id": .string(approvalId)])
    }

    public func sendRejected(job: GuiJob, reason: String, errorCode: BridgeErrorCode = .userRejected) async {
        try? await send(type: "job_rejected", payload: ["job_id": .string(job.jobId), "reason": .string(redactSensitive(String(reason.prefix(256)))), "error_code": .string(errorCode.rawValue)])
    }

    public func sendStarted(job: GuiJob) async {
        try? await send(type: "job_started", payload: ["job_id": .string(job.jobId), "prompt_hash": .string(hashText(job.prompt)), "prompt_chars": .number(Double(job.prompt.count))])
    }

    public func sendResult(_ result: JobResult) async {
        var payload: [String: JSONValue] = [
            "job_id": .string(result.jobId), "status": .string(result.status.rawValue),
            "error_message": .string(redactSensitive(String(result.errorMessage.prefix(4096)))),
            "reply_chars": .number(Double(result.reply.count))
        ]
        if !result.reply.isEmpty {
            payload["reply"] = .string(String(redactSensitive(result.reply).prefix(64_000)))
            payload["reply_hash"] = .string(hashText(result.reply))
        }
        if let code = result.errorCode { payload["error_code"] = .string(code.rawValue) }
        try? await send(type: "job_result", payload: payload)
    }

    private func sendRegister() async throws {
        let profiles = config.appProfiles.map { $0.appProfile }
        try await send(type: "register", payload: [
            "bridge_id": .string(config.bridgeId), "host_name": .string(config.hostName), "platform": .string("macos"),
            "capabilities": .array([.string("send_prompt"), .string("read_reply"), .string("cancel_job")]),
            "app_profiles": .array(profiles.map { .string($0) }), "approval_modes": .array([.string("review"), .string("auto")])
        ])
    }

    private func heartbeatLoop() async {
        while !Task.isCancelled {
            do {
                try await Task.sleep(nanoseconds: 15_000_000_000)
            } catch {
                return
            }
            if Task.isCancelled { return }
            do {
                try await send(type: "heartbeat", payload: ["bridge_id": .string(config.bridgeId)])
            } catch {
                if !Task.isCancelled && autoReconnectEnabled {
                    scheduleReconnect()
                }
                return
            }
        }
    }

    private func receiveLoop() async {
        guard let task else {
            if autoReconnectEnabled {
                scheduleReconnect()
            }
            return
        }
        do {
            while !Task.isCancelled {
                let message = try await task.receive()
                let data: Data?
                switch message {
                case .string(let string): data = string.data(using: .utf8)
                case .data(let value): data = value
                @unknown default: data = nil
                }
                guard let data else { continue }
                let decoder = JSONDecoder(); decoder.dateDecodingStrategy = .secondsSince1970
                guard let envelope = try? decoder.decode(BridgeEnvelope.self, from: data) else { continue }
                onEnvelope?(envelope)
                dispatch(envelope)
            }
        } catch {
            if !Task.isCancelled { updateState(.failed) }
        }

        if !Task.isCancelled && autoReconnectEnabled {
            scheduleReconnect()
        }
    }

    private var autoReconnectEnabled: Bool {
        stateLock.lock()
        let enabled = shouldReconnect
        stateLock.unlock()
        return enabled
    }

    private func markConnectionEstablished() -> Task<Void, Never>? {
        stateLock.lock()
        shouldReconnect = true
        reconnectAttempt = 0
        let pendingReconnect = reconnectTask
        reconnectTask = nil
        stateLock.unlock()
        return pendingReconnect
    }

    private func scheduleReconnect() {
        stateLock.lock()
        guard shouldReconnect, reconnectTask == nil else {
            stateLock.unlock()
            return
        }

        let index = min(reconnectAttempt, reconnectBackoffSeconds.count - 1)
        let delay = reconnectBackoffSeconds[index]
        reconnectAttempt = min(reconnectAttempt + 1, reconnectBackoffSeconds.count - 1)
        let reconnect = Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: delay * 1_000_000_000)
            } catch {
                return
            }
            guard let self, !Task.isCancelled, self.beginReconnectAttempt() else { return }
            do {
                try await self.connect()
            } catch {
                guard !Task.isCancelled, self.autoReconnectEnabled else { return }
                self.updateState(.failed)
                self.scheduleReconnect()
            }
        }
        reconnectTask = reconnect
        stateLock.unlock()

        receiveTask?.cancel()
        heartbeatTask?.cancel()
        receiveTask = nil
        heartbeatTask = nil
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        updateState(.failed)
    }

    private func beginReconnectAttempt() -> Bool {
        stateLock.lock()
        defer { stateLock.unlock() }
        guard shouldReconnect else { return false }
        reconnectTask = nil
        return true
    }

    private func dispatch(_ envelope: BridgeEnvelope) {
        switch envelope.type {
        case "gui_job":
            guard let data = try? JSONEncoder().encode(envelope.payload), let job = try? JSONDecoder().decode(GuiJob.self, from: data) else { return }
            onGuiJob?(job)
        case "cancel_job":
            let jobId = envelope.payload["job_id"]?.stringValue
            onCancelJob?(jobId ?? "", envelope.payload["reason"]?.stringValue)
        default: break
        }
    }

    private func updateState(_ value: MasterConnectionState) {
        stateLock.lock(); state = value; stateLock.unlock()
        onStateChange?(value)
    }
}
