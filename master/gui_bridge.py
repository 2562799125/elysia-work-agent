"""Pure protocol models and validation helpers for the v3.00 GUI Bridge.

The module deliberately has no FastAPI, SQLite, WebSocket, subprocess, or macOS
Accessibility dependency.  It is the small, deterministic boundary shared by
Master's future transport code and the Swift GUI Bridge implementation.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import time
import uuid
from typing import Any, Mapping


PROTOCOL_VERSION = "1.0"
APPROVAL_MODES = ("review", "auto")
FORBIDDEN_MODES = ("turbo",)
HEARTBEAT_INTERVAL_SECONDS = 15.0
HEARTBEAT_TIMEOUT_SECONDS = 45.0
MAX_PROMPT_CHARS = 32000
MAX_REPLY_CHARS = 64000
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

ERROR_CODES = frozenset(
    {
        "bridge_busy",
        "target_app_not_running",
        "target_window_not_found",
        "accessibility_denied",
        "ambiguous_input_control",
        "ambiguous_send_control",
        "prompt_verification_failed",
        "reply_not_detected",
        "reply_timeout",
        "user_rejected",
        "user_cancelled",
        "account_busy",
        "duplicate_job",
        "bridge_shutdown",
        "unsupported",
        "manual_copy_required",
    }
)

AUDIT_EVENTS = frozenset(
    {
        "gui_bridge_registered",
        "gui_bridge_disconnected",
        "gui_job_created",
        "gui_job_accepted",
        "gui_job_approval_requested",
        "gui_job_approved",
        "gui_job_rejected",
        "gui_job_started",
        "gui_job_succeeded",
        "gui_job_failed",
        "gui_job_cancelled",
        "gui_job_account_busy",
    }
)

# These are stable protocol identifiers.  The aliases let a client use the
# corresponding macOS bundle name while the wire format stays predictable.
SUPPORTED_APP_PROFILES = ("chatgpt", "codex", "antigravity")
_APP_PROFILE_ALIASES = {
    "chatgpt": "chatgpt",
    "chatgpt.app": "chatgpt",
    "chat-gpt": "chatgpt",
    "codex": "codex",
    "codex.app": "codex",
    "antigravity": "antigravity",
    "antigravity.app": "antigravity",
}

# A capability is an advertised, lower-case protocol token.  Unknown but
# syntactically valid capabilities are retained so a newer Bridge can register
# with an older Master without making the connection unusable.
_CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_IDENTIFIER_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,128}$")

MAX_ERROR_MESSAGE_CHARS = 4096
_MAX_AUDIT_STRING_CHARS = 512
_MAX_AUDIT_REASON_CHARS = 256

# The audit allow-list intentionally excludes prompt and reply.  A caller can
# log prompt_hash/prompt_chars and reply_chars without putting private content
# into the audit table.
_SAFE_AUDIT_KEYS = frozenset(
    {
        "bridge_id",
        "job_id",
        "app_profile",
        "status",
        "error_code",
        "error_message",
        "approval_mode",
        "permission_mode",
        "requires_user_approval",
        "timeout_seconds",
        "idempotency_key",
        "external_session_id",
        "account_id",
        "account_group_id",
        "host_name",
        "platform",
        "capabilities",
        "app_profiles",
        "reason",
        "phase",
        "duration_ms",
        "reply_chars",
        "prompt_chars",
        "prompt_hash",
        "source",
        "event",
        "cancel_requested",
        "created_at",
        "updated_at",
    }
)
_IDENTIFIER_AUDIT_KEYS = frozenset(
    {"bridge_id", "job_id", "idempotency_key", "external_session_id", "account_id", "account_group_id"}
)

_KEY_VALUE_NAMES = (
    r"API[_-]?KEY",
    r"ACCESS[_-]?TOKEN",
    r"REFRESH[_-]?TOKEN",
    r"TOKEN",
    r"COOKIE",
    r"PASSWORD",
    r"PASSWD",
    r"SECRET",
)
_KEY_VALUE_NAME_RE = "(?:" + "|".join(_KEY_VALUE_NAMES) + ")"
_BEARER_RE = re.compile(r"(?i)\bBearer(?P<space>[ \t]+)(?P<value>[^\s,;\]}]+)")
_SK_KEY_RE = re.compile(r"(?i)\bsk-[A-Za-z0-9][A-Za-z0-9._-]*")
_QUOTED_KEY_VALUE_RE = re.compile(
    rf"(?P<prefix>['\"]?\b{_KEY_VALUE_NAME_RE}\b['\"]?\s*[:=]\s*)(?P<quote>['\"])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_UNQUOTED_KEY_VALUE_RE = re.compile(
    rf"(?P<prefix>['\"]?\b{_KEY_VALUE_NAME_RE}\b['\"]?\s*[:=]\s*)(?!['\"])(?P<value>[^\s,;}}\]]+)",
    re.IGNORECASE,
)


def _raise(message: str) -> None:
    raise ValueError(message)


def _require_mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _raise(f"{field} must be an object")
    return value


def _required_string(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        _raise(f"{field} must be a string")
    result = value.strip()
    if not result or len(result) > max_length or any(ord(char) < 0x20 or ord(char) == 0x7F for char in result):
        _raise(f"{field} is invalid")
    return result


def _optional_string(value: Any, field: str, *, max_length: int = 256) -> str | None:
    if value is None:
        return None
    return _required_string(value, field, max_length=max_length)


def _as_sequence(value: Any, field: str) -> list[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, (list, tuple, set, frozenset)):
        _raise(f"{field} must be an array")
    return list(value)


def _normalise_app_profile(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    key = value.strip().lower().replace(" ", "")
    return _APP_PROFILE_ALIASES.get(key)


def _normalise_capabilities(value: Any, *, required: bool = False) -> list[str]:
    if value is None and not required:
        return []
    values = _as_sequence(value, "capabilities")
    result: list[str] = []
    for item in values:
        if not isinstance(item, str):
            continue
        capability = item.strip().lower()
        if _CAPABILITY_RE.fullmatch(capability) and capability not in result:
            result.append(capability)
    return result


def _normalise_app_profiles(value: Any, *, required: bool = False) -> list[str]:
    if value is None and not required:
        return []
    values = _as_sequence(value, "app_profiles")
    result: list[str] = []
    for item in values:
        profile = _normalise_app_profile(item)
        if profile and profile not in result:
            result.append(profile)
    if required and not result:
        _raise("app_profiles must contain a supported profile")
    return result


def _normalise_approval_modes(value: Any) -> list[str]:
    if value is None:
        return ["review"]
    values = _as_sequence(value, "approval_modes")
    modes: list[str] = []
    for item in values:
        if not isinstance(item, str):
            continue
        mode = item.strip().lower()
        if mode in FORBIDDEN_MODES:
            _raise(f"forbidden approval mode: {mode}")
        if mode in APPROVAL_MODES and mode not in modes:
            modes.append(mode)
    if not modes:
        # A bridge without any usable approval mode cannot safely accept jobs.
        _raise("approval_modes must contain review or auto")
    return modes


def _normalise_timeout(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _raise("timeout_seconds must be a number")
    timeout = float(value)
    if not math.isfinite(timeout) or not 10.0 <= timeout <= 900.0:
        _raise("timeout_seconds must be between 10 and 900")
    return int(timeout) if timeout.is_integer() else timeout


def is_loopback_host(host: str | None) -> bool:
    """Return whether *host* is a loopback name or address.

    Bracketed IPv6 literals and IPv4-mapped IPv6 loopback addresses are accepted.
    Host names other than ``localhost`` are intentionally rejected.
    """

    if not isinstance(host, str):
        return False
    value = host.strip()
    if not value:
        return False
    if len(value) >= 2 and value.startswith("[") and value.endswith("]"):
        value = value[1:-1].strip()
    if value.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(address.is_loopback or (address.version == 6 and address.ipv4_mapped and address.ipv4_mapped.is_loopback))


def hash_text(text: str) -> str:
    """Return a deterministic SHA-256 hexadecimal digest for UTF-8 text."""

    if not isinstance(text, str):
        _raise("text must be a string")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def redact_sensitive(text: str) -> str:
    """Redact common credentials from diagnostic text while preserving labels."""

    if not isinstance(text, str):
        _raise("text must be a string")
    result = _BEARER_RE.sub(lambda match: f"Bearer {match.group('value') and '[REDACTED]'}", text)
    result = _SK_KEY_RE.sub("sk-[REDACTED]", result)
    result = _QUOTED_KEY_VALUE_RE.sub(
        lambda match: f"{match.group('prefix')}{match.group('quote')}[REDACTED]{match.group('quote')}", result
    )
    result = _UNQUOTED_KEY_VALUE_RE.sub(lambda match: f"{match.group('prefix')}[REDACTED]", result)
    return result


def truncate_text(text: str, limit: int) -> tuple[str, bool]:
    """Truncate text to *limit* characters and report whether truncation happened."""

    if not isinstance(text, str):
        _raise("text must be a string")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        _raise("limit must be a non-negative integer")
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def mask_identifier(value: str) -> str:
    """Keep only a small prefix and suffix of an identifier for audit display."""

    if not isinstance(value, str):
        _raise("value must be a string")
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:2]}…{value[-2:]}"


def validate_register_payload(payload: dict) -> dict:
    """Validate and normalize a GUI Bridge ``register`` payload.

    Invalid list members are filtered so a forward-compatible client can still
    register.  Missing or unusable identity/profile fields remain hard errors.
    ``turbo`` is always rejected, even if it appears alongside a valid mode.
    """

    data = _require_mapping(payload, "payload")
    bridge_id = _required_string(data.get("bridge_id"), "bridge_id")
    host_name = _required_string(data.get("host_name"), "host_name")
    platform_value = _required_string(data.get("platform"), "platform", max_length=32).lower()
    if platform_value in {"mac", "macos", "mac os", "osx", "darwin"}:
        platform_value = "macos"
    else:
        _raise("platform must be macos")

    app_profiles = _normalise_app_profiles(data.get("app_profiles"), required=True)
    capabilities = _normalise_capabilities(data.get("capabilities"))
    approval_modes = _normalise_approval_modes(data.get("approval_modes"))
    protocol_version = data.get("protocol_version", PROTOCOL_VERSION)
    if not isinstance(protocol_version, str) or protocol_version.strip() != PROTOCOL_VERSION:
        _raise(f"unsupported protocol_version: {protocol_version!r}")

    return {
        "protocol_version": PROTOCOL_VERSION,
        "bridge_id": bridge_id,
        "host_name": host_name,
        "platform": platform_value,
        "capabilities": capabilities,
        "app_profiles": app_profiles,
        "approval_modes": approval_modes,
    }


def validate_job_request(payload: dict, bridge: dict | None = None) -> dict:
    """Validate and normalize a Master-to-Bridge ``gui_job`` request."""

    data = _require_mapping(payload, "payload")
    bridge_id = _required_string(data.get("bridge_id"), "bridge_id")
    if bridge is not None:
        bridge_data = _require_mapping(bridge, "bridge")
        registered_bridge_id = bridge_data.get("bridge_id")
        if registered_bridge_id is not None and _required_string(registered_bridge_id, "bridge.bridge_id") != bridge_id:
            _raise("bridge_id does not match registered bridge")

    target = _require_mapping(data.get("target"), "target")
    app_profile = _normalise_app_profile(target.get("app_profile"))
    if app_profile is None:
        _raise("unknown target.app_profile")
    if bridge is not None:
        registered_profiles = _normalise_app_profiles(bridge.get("app_profiles"), required=False)
        if app_profile not in registered_profiles:
            _raise("bridge does not support target.app_profile")

    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        _raise("prompt must be non-empty")
    if len(prompt) > MAX_PROMPT_CHARS:
        _raise(f"prompt exceeds {MAX_PROMPT_CHARS} characters")

    permission_mode_value = data.get("permission_mode", "review")
    if not isinstance(permission_mode_value, str):
        _raise("permission_mode must be review or auto")
    permission_mode = permission_mode_value.strip().lower()
    if permission_mode in FORBIDDEN_MODES:
        _raise(f"forbidden permission mode: {permission_mode}")
    if permission_mode not in APPROVAL_MODES:
        _raise("permission_mode must be review or auto")

    requires_user_approval = data.get("requires_user_approval", permission_mode == "review")
    if not isinstance(requires_user_approval, bool):
        _raise("requires_user_approval must be boolean")
    if permission_mode == "review":
        requires_user_approval = True

    timeout_seconds = _normalise_timeout(data.get("timeout_seconds", 300))

    idempotency_key = data.get("idempotency_key")
    if idempotency_key is None or idempotency_key == "":
        idempotency_key = str(uuid.uuid4())
    else:
        idempotency_key = _required_string(idempotency_key, "idempotency_key", max_length=256)

    external_session_id = _optional_string(data.get("external_session_id"), "external_session_id", max_length=256)
    account_id = _optional_string(data.get("account_id"), "account_id", max_length=256)
    account_group_id = _optional_string(data.get("account_group_id"), "account_group_id", max_length=256)

    normalized: dict[str, Any] = {
        "bridge_id": bridge_id,
        "target": {"app_profile": app_profile},
        "prompt": prompt,
        "permission_mode": permission_mode,
        "requires_user_approval": requires_user_approval,
        "timeout_seconds": timeout_seconds,
        "idempotency_key": idempotency_key,
        "external_session_id": external_session_id,
    }
    if account_id is not None:
        normalized["account_id"] = account_id
    if account_group_id is not None:
        normalized["account_group_id"] = account_group_id
    return normalized


def _normalise_result_text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    redacted = redact_sensitive(value)
    return truncate_text(redacted, limit)[0]


def normalize_job_result(payload: dict) -> dict:
    """Normalize a Bridge result and prevent an empty successful reply."""

    data = _require_mapping(payload, "payload")
    raw_status = data.get("status", "failed")
    status = raw_status.strip().lower() if isinstance(raw_status, str) else ""
    allowed_statuses = {"succeeded", "failed", "cancelled", "unsupported", "manual_copy_required"}
    unknown_status = status not in allowed_statuses
    if unknown_status:
        status = "failed"

    reply = _normalise_result_text(data.get("reply"), MAX_REPLY_CHARS)
    error_message = _normalise_result_text(data.get("error_message"), MAX_ERROR_MESSAGE_CHARS)
    raw_error_code = data.get("error_code")
    error_code = raw_error_code.strip().lower() if isinstance(raw_error_code, str) else None
    unknown_error = bool(error_code) and error_code not in ERROR_CODES
    if unknown_error:
        error_code = None

    if status == "succeeded" and not reply.strip():
        status = "failed"
        reply = ""
        error_code = "reply_not_detected"
        if not error_message:
            error_message = "Reply was not detected"
    elif status == "succeeded":
        # A successful result carries no failure code.  An untrusted code is
        # discarded instead of being allowed to make a success look meaningful.
        error_code = None
    elif status == "cancelled" and not error_code:
        error_code = "user_cancelled"
    elif status == "unsupported" and not error_code:
        error_code = "unsupported"
    elif status == "manual_copy_required" and not error_code:
        error_code = "manual_copy_required"
    elif status == "failed" and not error_code:
        error_code = "unsupported"

    if unknown_status and not error_message:
        error_message = "Unknown job status was normalized to failed"
    if unknown_error and not error_message:
        error_message = "Unknown error code was normalized"

    return {
        "status": status,
        "reply": reply,
        "error_code": error_code,
        "error_message": error_message,
    }


def is_heartbeat_expired(
    last_seen: float,
    now: float | None = None,
    timeout: float = HEARTBEAT_TIMEOUT_SECONDS,
) -> bool:
    """Return whether a bridge heartbeat has reached its timeout."""

    if isinstance(last_seen, bool) or not isinstance(last_seen, (int, float)):
        _raise("last_seen must be a number")
    if now is None:
        now = time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        _raise("now must be a number")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        _raise("timeout must be a number")
    if not all(math.isfinite(float(value)) for value in (last_seen, now, timeout)) or timeout < 0:
        _raise("heartbeat values must be finite and timeout must be non-negative")
    return float(now) - float(last_seen) >= float(timeout)


def _audit_value(key: str, value: Any) -> Any:
    if key in _IDENTIFIER_AUDIT_KEYS:
        if not isinstance(value, str):
            return None
        return mask_identifier(value)
    if isinstance(value, str):
        limit = _MAX_AUDIT_REASON_CHARS if key == "reason" else _MAX_AUDIT_STRING_CHARS
        return truncate_text(redact_sensitive(value), limit)[0]
    if isinstance(value, (bool, int, float)) or value is None:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if key in {"capabilities", "app_profiles"} and isinstance(value, (list, tuple, set, frozenset)):
        clean: list[str] = []
        for item in value:
            if isinstance(item, str):
                item_value = truncate_text(redact_sensitive(item), 128)[0]
                if item_value not in clean:
                    clean.append(item_value)
        return clean
    return None


def build_audit_detail(**fields: Any) -> str:
    """Serialize an allow-listed, redacted audit metadata object.

    Prompt and reply fields are intentionally dropped.  Callers should provide
    ``prompt_hash``/``prompt_chars`` and ``reply_chars`` when those facts are
    useful to an operator.
    """

    safe: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in _SAFE_AUDIT_KEYS:
            continue
        normalized = _audit_value(key, value)
        if normalized is not None or value is None:
            safe[key] = normalized
    return json.dumps(safe, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
