import Foundation
import CryptoKit

public let bridgeProtocolVersion = "1.0"

public enum BridgeErrorCode: String, Codable, CaseIterable, Sendable {
    case bridgeBusy = "bridge_busy"
    case targetAppNotRunning = "target_app_not_running"
    case targetWindowNotFound = "target_window_not_found"
    case accessibilityDenied = "accessibility_denied"
    case ambiguousInputControl = "ambiguous_input_control"
    case ambiguousSendControl = "ambiguous_send_control"
    case promptVerificationFailed = "prompt_verification_failed"
    case replyNotDetected = "reply_not_detected"
    case replyTimeout = "reply_timeout"
    case userRejected = "user_rejected"
    case userCancelled = "user_cancelled"
    case accountBusy = "account_busy"
    case duplicateJob = "duplicate_job"
    case bridgeShutdown = "bridge_shutdown"
    case unsupported = "unsupported"
    case manualCopyRequired = "manual_copy_required"
}

public enum PermissionMode: String, Codable, CaseIterable, Sendable {
    case review
    case auto
    case turbo
}

public struct AppProfileConfig: Codable, Identifiable, Hashable, Sendable {
    public var appProfile: String
    public var bundleIdentifiers: [String]
    public var windowTitleHints: [String]
    public var inputRoleHints: [String]
    public var sendRoleHints: [String]
    public var stopRoleHints: [String]
    public var replyRoleHints: [String]
    public var accountIdentifier: String?
    public var accountGroupId: String?

    public var id: String { appProfile }

    public init(
        appProfile: String,
        bundleIdentifiers: [String] = [],
        windowTitleHints: [String] = [],
        inputRoleHints: [String] = ["AXTextArea", "AXTextField", "AXComboBox"],
        sendRoleHints: [String] = ["AXButton"],
        stopRoleHints: [String] = ["AXButton"],
        replyRoleHints: [String] = ["AXStaticText", "AXTextArea", "AXWebArea"],
        accountIdentifier: String? = nil,
        accountGroupId: String? = nil
    ) {
        self.appProfile = appProfile
        self.bundleIdentifiers = bundleIdentifiers
        self.windowTitleHints = windowTitleHints
        self.inputRoleHints = inputRoleHints
        self.sendRoleHints = sendRoleHints
        self.stopRoleHints = stopRoleHints
        self.replyRoleHints = replyRoleHints
        self.accountIdentifier = accountIdentifier
        self.accountGroupId = accountGroupId
    }

    private enum CodingKeys: String, CodingKey {
        case appProfile = "app_profile"
        case bundleIdentifiers = "bundle_identifiers"
        case windowTitleHints = "window_title_hints"
        case inputRoleHints = "input_role_hints"
        case sendRoleHints = "send_role_hints"
        case stopRoleHints = "stop_role_hints"
        case replyRoleHints = "reply_role_hints"
        case accountIdentifier = "account_identifier"
        case accountGroupId = "account_group_id"
    }
}

public struct BridgeConfig: Codable, Sendable {
    public var bridgeId: String
    public var hostName: String
    public var masterURL: URL
    public var hubToken: String
    public var defaultPermissionMode: PermissionMode
    public var allowAutoMode: Bool
    public var accountGroupId: String?
    public var appProfiles: [AppProfileConfig]
    public var auditLogPath: String?

    public init(
        bridgeId: String = "bridge-macos",
        hostName: String = Host.current().localizedName ?? "macOS",
        masterURL: URL = URL(string: "ws://127.0.0.1:8000/ws/gui-bridge")!,
        hubToken: String = "",
        defaultPermissionMode: PermissionMode = .review,
        allowAutoMode: Bool = false,
        accountGroupId: String? = nil,
        appProfiles: [AppProfileConfig] = [],
        auditLogPath: String? = nil
    ) {
        self.bridgeId = bridgeId
        self.hostName = hostName
        self.masterURL = masterURL
        self.hubToken = hubToken
        self.defaultPermissionMode = defaultPermissionMode
        self.allowAutoMode = allowAutoMode
        self.accountGroupId = accountGroupId
        self.appProfiles = Self.deduplicatedProfiles(appProfiles)
        self.auditLogPath = auditLogPath
    }

    public static func deduplicatedProfiles(_ profiles: [AppProfileConfig]) -> [AppProfileConfig] {
        func normalized(_ value: String) -> String {
            value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        }

        func priority(for profile: AppProfileConfig) -> Int {
            switch normalized(profile.appProfile) {
            case "codex":
                return 0
            case "chatgpt":
                return 1
            case "antigravity":
                return 2
            default:
                return 10
            }
        }

        let orderedProfiles = profiles.enumerated().sorted { lhs, rhs in
            let lhsPriority = priority(for: lhs.element)
            let rhsPriority = priority(for: rhs.element)
            if lhsPriority != rhsPriority {
                return lhsPriority < rhsPriority
            }

            let lhsName = normalized(lhs.element.appProfile)
            let rhsName = normalized(rhs.element.appProfile)
            if lhsName != rhsName {
                return lhsName < rhsName
            }
            return lhs.offset < rhs.offset
        }

        var occupiedBundleIdentifiers = Set<String>()
        var seenProfilesWithoutBundleIdentifier = Set<String>()
        var result: [AppProfileConfig] = []
        result.reserveCapacity(profiles.count)

        for (_, profile) in orderedProfiles {
            let bundleIdentifiers = Set(
                profile.bundleIdentifiers
                    .map(normalized)
                    .filter { !$0.isEmpty }
            )

            if bundleIdentifiers.isEmpty {
                let profileKey = normalized(profile.appProfile)
                guard seenProfilesWithoutBundleIdentifier.insert(profileKey).inserted else {
                    continue
                }
            } else {
                guard bundleIdentifiers.isDisjoint(with: occupiedBundleIdentifiers) else {
                    continue
                }
                occupiedBundleIdentifiers.formUnion(bundleIdentifiers)
            }

            result.append(profile)
        }

        return result
    }

    public init(
        bridgeId: String = "bridge-macos",
        hostName: String = Host.current().localizedName ?? "macOS",
        masterURL: String,
        hubToken: String = "",
        defaultPermissionMode: PermissionMode = .review,
        allowAutoMode: Bool = false,
        accountGroupId: String? = nil,
        appProfiles: [AppProfileConfig] = [],
        auditLogPath: String? = nil
    ) throws {
        guard let url = URL(string: masterURL), isLoopbackHost(urlString: masterURL) else {
            throw BridgeError(code: .unsupported, message: "Master WebSocket URL must be loopback")
        }
        self.init(bridgeId: bridgeId, hostName: hostName, masterURL: url, hubToken: hubToken,
                  defaultPermissionMode: defaultPermissionMode, allowAutoMode: allowAutoMode,
                  accountGroupId: accountGroupId, appProfiles: appProfiles, auditLogPath: auditLogPath)
        try validate()
    }

    private enum CodingKeys: String, CodingKey {
        case bridgeId = "bridge_id"
        case hostName = "host_name"
        case masterURL = "master_url"
        case hubToken = "hub_token"
        case defaultPermissionMode = "default_permission_mode"
        case allowAutoMode = "allow_auto_mode"
        case accountGroupId = "account_group_id"
        case appProfiles = "app_profiles"
        case auditLogPath = "audit_log_path"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        bridgeId = try c.decodeIfPresent(String.self, forKey: .bridgeId) ?? "bridge-macos"
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? (Host.current().localizedName ?? "macOS")
        let urlString = try c.decodeIfPresent(String.self, forKey: .masterURL) ?? "ws://127.0.0.1:8000/ws/gui-bridge"
        guard let url = URL(string: urlString), isLoopbackHost(urlString: urlString) else {
            throw BridgeError(code: .unsupported, message: "Master WebSocket URL must be loopback")
        }
        masterURL = url
        hubToken = try c.decodeIfPresent(String.self, forKey: .hubToken) ?? ProcessInfo.processInfo.environment["HUB_TOKEN"] ?? ""
        defaultPermissionMode = try c.decodeIfPresent(PermissionMode.self, forKey: .defaultPermissionMode) ?? .review
        allowAutoMode = try c.decodeIfPresent(Bool.self, forKey: .allowAutoMode) ?? false
        accountGroupId = try c.decodeIfPresent(String.self, forKey: .accountGroupId)
        let decodedProfiles = try c.decodeIfPresent([AppProfileConfig].self, forKey: .appProfiles) ?? []
        appProfiles = Self.deduplicatedProfiles(decodedProfiles)
        auditLogPath = try c.decodeIfPresent(String.self, forKey: .auditLogPath)
        try validate()
    }

    public func validate() throws {
        guard isLoopbackHost(urlString: masterURL.absoluteString) else {
            throw BridgeError(code: .unsupported, message: "Master WebSocket URL must be loopback")
        }
        guard defaultPermissionMode != .turbo else {
            throw BridgeError(code: .unsupported, message: "turbo permission mode is forbidden")
        }
    }

    public static func load(from url: URL) throws -> BridgeConfig {
        let data = try Data(contentsOf: url)
        var config = try JSONDecoder().decode(BridgeConfig.self, from: data)
        if config.hubToken.isEmpty {
            config.hubToken = ProcessInfo.processInfo.environment["HUB_TOKEN"] ?? ""
        }
        try config.validate()
        return config
    }
}

public struct BridgeError: Error, Codable, Equatable, Sendable, LocalizedError {
    public let code: BridgeErrorCode
    public let message: String
    public init(code: BridgeErrorCode, message: String) {
        self.code = code
        self.message = message
    }
    public var errorDescription: String? { message }
}

public enum JSONValue: Codable, Equatable, Sendable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case object([String: JSONValue])
    case array([JSONValue])
    case null

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null; return }
        if let value = try? c.decode(Bool.self) { self = .bool(value); return }
        if let value = try? c.decode(Double.self) { self = .number(value); return }
        if let value = try? c.decode(String.self) { self = .string(value); return }
        if let value = try? c.decode([String: JSONValue].self) { self = .object(value); return }
        if let value = try? c.decode([JSONValue].self) { self = .array(value); return }
        throw DecodingError.dataCorruptedError(in: c, debugDescription: "Unsupported JSON value")
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let value): try c.encode(value)
        case .number(let value): try c.encode(value)
        case .bool(let value): try c.encode(value)
        case .object(let value): try c.encode(value)
        case .array(let value): try c.encode(value)
        case .null: try c.encodeNil()
        }
    }

    public var stringValue: String? { if case .string(let value) = self { return value }; return nil }
    public var objectValue: [String: JSONValue]? { if case .object(let value) = self { return value }; return nil }
}

public struct BridgeEnvelope: Codable, Sendable {
    public var type: String
    public var protocolVersion: String
    public var messageId: String
    public var sentAt: Date
    public var payload: [String: JSONValue]

    public init(type: String, payload: [String: JSONValue], messageId: String = UUID().uuidString,
                sentAt: Date = Date(), protocolVersion: String = bridgeProtocolVersion) {
        self.type = type
        self.protocolVersion = protocolVersion
        self.messageId = messageId
        self.sentAt = sentAt
        self.payload = payload
    }

    private enum CodingKeys: String, CodingKey {
        case type
        case protocolVersion = "protocol_version"
        case messageId = "message_id"
        case sentAt = "sent_at"
        case payload
    }

    public func encodedData() throws -> Data {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .secondsSince1970
        return try encoder.encode(self)
    }
}

public struct GuiTarget: Codable, Hashable, Sendable {
    public var appProfile: String
    public init(appProfile: String) { self.appProfile = appProfile }
    private enum CodingKeys: String, CodingKey { case appProfile = "app_profile" }
}

public struct GuiJob: Codable, Hashable, Sendable {
    public var jobId: String
    public var bridgeId: String
    public var target: GuiTarget
    public var prompt: String
    public var permissionMode: PermissionMode
    public var requiresUserApproval: Bool
    public var timeoutSeconds: TimeInterval
    public var idempotencyKey: String
    public var externalSessionId: String?
    public var accountId: String?
    public var accountGroupId: String?

    public init(jobId: String, bridgeId: String, target: GuiTarget, prompt: String,
                permissionMode: PermissionMode = .review, requiresUserApproval: Bool = true,
                timeoutSeconds: TimeInterval = 300, idempotencyKey: String,
                externalSessionId: String? = nil, accountId: String? = nil, accountGroupId: String? = nil) {
        self.jobId = jobId; self.bridgeId = bridgeId; self.target = target; self.prompt = prompt
        self.permissionMode = permissionMode; self.requiresUserApproval = requiresUserApproval
        self.timeoutSeconds = timeoutSeconds; self.idempotencyKey = idempotencyKey
        self.externalSessionId = externalSessionId; self.accountId = accountId; self.accountGroupId = accountGroupId
    }

    private enum CodingKeys: String, CodingKey {
        case jobId = "job_id", bridgeId = "bridge_id", target, prompt
        case permissionMode = "permission_mode", requiresUserApproval = "requires_user_approval"
        case timeoutSeconds = "timeout_seconds", idempotencyKey = "idempotency_key"
        case externalSessionId = "external_session_id", accountId = "account_id", accountGroupId = "account_group_id"
    }
}

public enum JobStatus: String, Codable, Sendable { case succeeded, failed, cancelled, unsupported, manualCopyRequired = "manual_copy_required" }

public struct JobResult: Codable, Hashable, Sendable {
    public var jobId: String
    public var status: JobStatus
    public var reply: String
    public var errorCode: BridgeErrorCode?
    public var errorMessage: String
    public var replyChars: Int
    public var replyHash: String?

    public init(jobId: String, status: JobStatus, reply: String = "", errorCode: BridgeErrorCode? = nil,
                errorMessage: String = "") {
        self.jobId = jobId; self.status = status; self.reply = reply; self.errorCode = errorCode
        self.errorMessage = errorMessage; self.replyChars = reply.count
        self.replyHash = reply.isEmpty ? nil : hashText(reply)
    }

    private enum CodingKeys: String, CodingKey {
        case jobId = "job_id", status, reply, errorCode = "error_code", errorMessage = "error_message"
        case replyChars = "reply_chars", replyHash = "reply_hash"
    }
}

public struct JobApproval: Codable, Hashable, Sendable {
    public var jobId: String
    public var approvalId: String
    public var operatorName: String?
    public init(jobId: String, approvalId: String = UUID().uuidString, operatorName: String? = nil) {
        self.jobId = jobId; self.approvalId = approvalId; self.operatorName = operatorName
    }
}

public func hashText(_ text: String) -> String {
    SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
}

public func maskIdentifier(_ value: String) -> String {
    guard !value.isEmpty else { return "" }
    if value.count <= 4 { return String(repeating: "*", count: value.count) }
    return "\(value.prefix(2))…\(value.suffix(2))"
}

public func redactSensitive(_ text: String) -> String {
    var result = text
    let patterns: [(String, String)] = [
        (#"(?i)\bBearer[ \t]+[^\s,;\]}]+"#, "Bearer [REDACTED]"),
        (#"(?i)\bsk-[A-Za-z0-9][A-Za-z0-9._-]*"#, "sk-[REDACTED]"),
        (#"(?i)(['\"]?)(API[_-]?KEY|ACCESS[_-]?TOKEN|REFRESH[_-]?TOKEN|TOKEN|COOKIE|PASSWORD|PASSWD|SECRET)\1\s*[:=]\s*(['\"]?)[^\s,;\]}]+\3"#, "$1$2$1=[REDACTED]")
    ]
    for (pattern, replacement) in patterns {
        guard let regex = try? NSRegularExpression(pattern: pattern) else { continue }
        let range = NSRange(result.startIndex..<result.endIndex, in: result)
        result = regex.stringByReplacingMatches(in: result, range: range, withTemplate: replacement)
    }
    return result
}

public func isLoopbackHost(urlString: String) -> Bool {
    guard let url = URL(string: urlString), let host = url.host?.lowercased(), !host.isEmpty else { return false }
    guard url.user == nil else { return false }
    if host == "localhost" || host == "127.0.0.1" || host == "::1" { return true }
    if host == "[::1]" { return true }
    if host.hasPrefix("::ffff:") {
        return host == "::ffff:127.0.0.1"
    }
    return false
}
