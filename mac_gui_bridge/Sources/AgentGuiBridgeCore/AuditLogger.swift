import Foundation

public final class AuditLogger {
    public let fileURL: URL
    private let lock = NSLock()
    private let safeKeys: Set<String> = [
        "event", "bridge_id", "job_id", "status", "error_code", "error_message", "app_profile",
        "permission_mode", "approval_mode", "account_group_id", "account_id", "external_session_id",
        "prompt_hash", "prompt_chars", "reply_hash", "reply_chars", "duration_ms", "phase", "reason",
        "queue_position", "created_at", "updated_at", "source"
    ]

    public init(fileURL: URL) { self.fileURL = fileURL }

    @discardableResult
    public func append(event: String, metadata: [String: Any] = [:]) -> Bool {
        var record: [String: Any] = ["event": redactSensitive(event), "timestamp": Date().timeIntervalSince1970]
        for (key, value) in metadata where safeKeys.contains(key.lowercased()) {
            let normalizedKey = key.lowercased()
            if normalizedKey == "prompt" || normalizedKey == "reply" || normalizedKey == "text" || normalizedKey == "content" { continue }
            if let normalized = normalize(value, key: normalizedKey) {
                record[normalizedKey] = normalized
            }
        }
        guard JSONSerialization.isValidJSONObject(record), let data = try? JSONSerialization.data(withJSONObject: record, options: [.sortedKeys]) else { return false }
        lock.lock(); defer { lock.unlock() }
        do {
            try FileManager.default.createDirectory(at: fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            let line = data + Data([0x0A])
            if FileManager.default.fileExists(atPath: fileURL.path) {
                let handle = try FileHandle(forWritingTo: fileURL)
                try handle.seekToEnd()
                try handle.write(contentsOf: line)
                try handle.close()
            } else {
                try line.write(to: fileURL, options: .atomic)
            }
            return true
        } catch { return false }
    }

    @discardableResult
    public func record(event: String, metadata: [String: Any] = [:]) -> Bool { append(event: event, metadata: metadata) }
    @discardableResult
    public func log(event: String, metadata: [String: Any] = [:]) -> Bool { append(event: event, metadata: metadata) }

    private func normalize(_ value: Any, key: String) -> Any? {
        switch value {
        case let value as String:
            if key == "prompt_hash" || key == "reply_hash" { return value }
            return String(redactSensitive(value).prefix(key == "reason" ? 256 : 512))
        case let value as NSNumber: return value
        case let value as Bool: return value
        case let value as Int: return value
        case let value as Double where value.isFinite: return value
        case let values as [String]: return values.prefix(32).map { String(redactSensitive($0).prefix(128)) }
        default: return nil
        }
    }
}
