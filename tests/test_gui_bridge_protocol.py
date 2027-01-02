"""Unit tests for the framework-free v3.00 GUI Bridge protocol model."""
from __future__ import annotations

import hashlib
import json
import re
import uuid

import pytest

from master.gui_bridge import (
    APPROVAL_MODES,
    AUDIT_EVENTS,
    ERROR_CODES,
    FORBIDDEN_MODES,
    HEARTBEAT_TIMEOUT_SECONDS,
    LOOPBACK_HOSTS,
    MAX_PROMPT_CHARS,
    MAX_REPLY_CHARS,
    PROTOCOL_VERSION,
    build_audit_detail,
    hash_text,
    is_heartbeat_expired,
    is_loopback_host,
    mask_identifier,
    normalize_job_result,
    redact_sensitive,
    truncate_text,
    validate_job_request,
    validate_register_payload,
)


VALID_REGISTER = {
    "bridge_id": "bridge-macbook",
    "host_name": "Alice-Mac",
    "platform": "macOS",
    "capabilities": ["send_prompt", "read_reply", "  ", None, "Bad Capability!", "send_prompt"],
    "app_profiles": ["ChatGPT.app", "Codex", "unknown.app", "ChatGPT.app"],
    "approval_modes": ["review", "auto", "unsupported"],
}
VALID_BRIDGE = {
    "bridge_id": "bridge-macbook",
    "app_profiles": ["chatgpt", "codex", "antigravity"],
}


def test_loopback_hosts_include_names_brackets_and_ipv4_mapped_ipv6() -> None:
    assert LOOPBACK_HOSTS == ("127.0.0.1", "localhost", "::1")
    for host in ("127.0.0.1", "127.0.0.2", "LOCALHOST", "[::1]", "::1", "::ffff:127.0.0.1", "[::ffff:127.0.0.1]"):
        assert is_loopback_host(host), host
    for host in (None, "", " ", "192.168.1.3", "8.8.8.8", "example.local", "::ffff:192.168.1.3", "127.0.0.1:8000"):
        assert not is_loopback_host(host), host


def test_hash_text_is_sha256_hex() -> None:
    assert hash_text("hello") == hashlib.sha256(b"hello").hexdigest()
    assert len(hash_text("中文")) == 64
    with pytest.raises(ValueError):
        hash_text(123)  # type: ignore[arg-type]


def test_redact_sensitive_covers_bearer_keys_sk_keys_and_cookie_pairs() -> None:
    source = (
        "Authorization: Bearer abc.def/ghi== sk-proj-123456 "
        'API_KEY="api-secret" TOKEN=token-secret COOKIE: cookie-secret '
        'PASSWORD: "password-secret"'
    )
    result = redact_sensitive(source)
    assert "abc.def/ghi" not in result
    assert "sk-proj-123456" not in result
    for secret in ("api-secret", "token-secret", "cookie-secret", "password-secret"):
        assert secret not in result
    assert "Bearer [REDACTED]" in result
    assert "API_KEY=\"[REDACTED]\"" in result
    assert "TOKEN=[REDACTED]" in result
    assert "COOKIE: [REDACTED]" in result
    assert redact_sensitive("nothing private") == "nothing private"


def test_truncate_text_reports_boundary_and_rejects_negative_limit() -> None:
    assert truncate_text("abc", 3) == ("abc", False)
    assert truncate_text("abc", 2) == ("ab", True)
    assert truncate_text("abc", 0) == ("", True)
    with pytest.raises(ValueError):
        truncate_text("abc", -1)


def test_mask_identifier_never_returns_complete_identifier() -> None:
    assert mask_identifier("") == ""
    assert mask_identifier("abc") == "***"
    assert mask_identifier("account-1234") == "ac…34"
    assert "account-1234" not in mask_identifier("account-1234")
    with pytest.raises(ValueError):
        mask_identifier(None)  # type: ignore[arg-type]


def test_register_payload_normalizes_profiles_and_filters_invalid_list_members() -> None:
    result = validate_register_payload(VALID_REGISTER)
    assert result["protocol_version"] == PROTOCOL_VERSION
    assert result["bridge_id"] == "bridge-macbook"
    assert result["platform"] == "macos"
    assert result["capabilities"] == ["send_prompt", "read_reply"]
    assert result["app_profiles"] == ["chatgpt", "codex"]
    assert result["approval_modes"] == ["review", "auto"]


def test_register_payload_defaults_review_and_rejects_turbo() -> None:
    payload = {key: value for key, value in VALID_REGISTER.items() if key != "approval_modes"}
    result = validate_register_payload(payload)
    assert result["approval_modes"] == ["review"]
    with pytest.raises(ValueError, match="turbo"):
        validate_register_payload({**VALID_REGISTER, "approval_modes": ["review", "turbo"]})
    with pytest.raises(ValueError):
        validate_register_payload({**VALID_REGISTER, "platform": "windows"})
    with pytest.raises(ValueError):
        validate_register_payload({**VALID_REGISTER, "app_profiles": ["unknown"]})


def test_job_request_defaults_review_forces_approval_and_checks_bridge_profile() -> None:
    request = validate_job_request(
        {
            "bridge_id": "bridge-macbook",
            "target": {"app_profile": "ChatGPT.app"},
            "prompt": "请总结当前会话",
            "requires_user_approval": False,
        },
        VALID_BRIDGE,
    )
    assert request["target"] == {"app_profile": "chatgpt"}
    assert request["permission_mode"] == "review"
    assert request["requires_user_approval"] is True
    assert request["timeout_seconds"] == 300
    uuid.UUID(request["idempotency_key"])
    assert request["external_session_id"] is None

    auto_request = validate_job_request(
        {
            "bridge_id": "bridge-macbook",
            "target": {"app_profile": "codex"},
            "prompt": "hello",
            "permission_mode": "auto",
            "requires_user_approval": False,
            "timeout_seconds": 10,
            "idempotency_key": "idem-1",
            "external_session_id": "session-1",
        },
        VALID_BRIDGE,
    )
    assert auto_request["permission_mode"] == "auto"
    assert auto_request["requires_user_approval"] is False
    assert auto_request["timeout_seconds"] == 10
    assert auto_request["idempotency_key"] == "idem-1"
    assert auto_request["external_session_id"] == "session-1"


def test_job_request_rejects_empty_long_unknown_and_forbidden_inputs() -> None:
    base = {"bridge_id": "bridge-macbook", "target": {"app_profile": "codex"}, "prompt": "ok"}
    with pytest.raises(ValueError, match="non-empty"):
        validate_job_request({**base, "prompt": " \n"}, VALID_BRIDGE)
    with pytest.raises(ValueError, match="exceeds"):
        validate_job_request({**base, "prompt": "x" * (MAX_PROMPT_CHARS + 1)}, VALID_BRIDGE)
    with pytest.raises(ValueError, match="unknown"):
        validate_job_request({**base, "target": {"app_profile": "Safari.app"}}, VALID_BRIDGE)
    with pytest.raises(ValueError, match="turbo"):
        validate_job_request({**base, "permission_mode": "turbo"}, VALID_BRIDGE)
    with pytest.raises(ValueError):
        validate_job_request({**base, "permission_mode": "invalid"}, VALID_BRIDGE)
    with pytest.raises(ValueError):
        validate_job_request({**base, "timeout_seconds": 9}, VALID_BRIDGE)
    with pytest.raises(ValueError):
        validate_job_request({**base, "timeout_seconds": 901}, VALID_BRIDGE)
    with pytest.raises(ValueError):
        validate_job_request({**base, "bridge_id": "other-bridge"}, VALID_BRIDGE)
    with pytest.raises(ValueError):
        validate_job_request({**base, "target": {"app_profile": "antigravity"}}, {"bridge_id": "bridge-macbook", "app_profiles": ["codex"]})


def test_normalize_result_downgrades_empty_success_and_redacts_limits() -> None:
    empty = normalize_job_result({"status": "succeeded", "reply": "   "})
    assert empty["status"] == "failed"
    assert empty["error_code"] == "reply_not_detected"
    assert empty["reply"] == ""

    long_reply = "Bearer secret-token " + "x" * (MAX_REPLY_CHARS + 100)
    result = normalize_job_result(
        {
            "status": "succeeded",
            "reply": long_reply,
            "error_code": "unknown-code",
            "error_message": 'TOKEN="private-token" ' + "e" * 5000,
        }
    )
    assert result["status"] == "succeeded"
    assert result["error_code"] is None
    assert len(result["reply"]) <= MAX_REPLY_CHARS
    assert "secret-token" not in result["reply"]
    assert "private-token" not in result["error_message"]
    assert len(result["error_message"]) <= 4096


def test_normalize_result_preserves_unsupported_and_manual_copy_required() -> None:
    unsupported = normalize_job_result({"status": "unsupported", "error_code": "unsupported", "error_message": "unsupported app"})
    manual = normalize_job_result({"status": "manual_copy_required", "error_code": "manual_copy_required", "reply": "copy"})
    assert unsupported["status"] == "unsupported"
    assert unsupported["error_code"] == "unsupported"
    assert manual["status"] == "manual_copy_required"
    assert manual["error_code"] == "manual_copy_required"
    unknown = normalize_job_result({"status": "failed", "error_code": "made_up"})
    assert unknown["status"] == "failed"
    assert unknown["error_code"] == "unsupported"


def test_heartbeat_expiry_uses_timeout_boundary_and_default() -> None:
    assert not is_heartbeat_expired(100.0, now=100.0 + HEARTBEAT_TIMEOUT_SECONDS - 0.01)
    assert is_heartbeat_expired(100.0, now=100.0 + HEARTBEAT_TIMEOUT_SECONDS)
    assert is_heartbeat_expired(1.0, now=100.0, timeout=10.0)
    assert not is_heartbeat_expired(100.0, now=90.0)
    with pytest.raises(ValueError):
        is_heartbeat_expired(0, now=0, timeout=-1)


def test_build_audit_detail_allowlists_metadata_and_never_logs_prompt_or_token() -> None:
    prompt = "This is a complete private prompt that must not be logged"
    detail = build_audit_detail(
        job_id="job-123456",
        account_id="account-secret-123",
        status="failed",
        error_code="reply_not_detected",
        reason='Bearer private-token TOKEN="cookie-secret"',
        prompt=prompt,
        reply="full private reply",
        token="sk-proj-private",
        prompt_hash=hash_text(prompt),
        prompt_chars=len(prompt),
        reply_chars=42,
        ignored_object={"secret": "value"},
    )
    parsed = json.loads(detail)
    assert parsed["status"] == "failed"
    assert parsed["account_id"] != "account-secret-123"
    assert parsed["prompt_hash"] == hash_text(prompt)
    assert parsed["prompt_chars"] == len(prompt)
    assert "prompt" not in parsed
    assert "reply" not in parsed
    assert "token" not in parsed
    serialized = json.dumps(parsed, ensure_ascii=False)
    assert prompt not in serialized
    assert "private-token" not in serialized
    assert "cookie-secret" not in serialized
    assert "sk-proj-private" not in serialized


def test_protocol_constant_sets_contain_complete_error_and_audit_taxonomy() -> None:
    assert APPROVAL_MODES == ("review", "auto")
    assert FORBIDDEN_MODES == ("turbo",)
    assert {
        "bridge_busy", "target_app_not_running", "target_window_not_found", "accessibility_denied",
        "ambiguous_input_control", "ambiguous_send_control", "prompt_verification_failed",
        "reply_not_detected", "reply_timeout", "user_rejected", "user_cancelled", "account_busy",
        "duplicate_job", "bridge_shutdown", "unsupported", "manual_copy_required",
    } <= ERROR_CODES
    assert {
        "gui_bridge_registered", "gui_bridge_disconnected", "gui_job_created", "gui_job_accepted",
        "gui_job_approval_requested", "gui_job_approved", "gui_job_rejected", "gui_job_started",
        "gui_job_succeeded", "gui_job_failed", "gui_job_cancelled", "gui_job_account_busy",
    } <= AUDIT_EVENTS
