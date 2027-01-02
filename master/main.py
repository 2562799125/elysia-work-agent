"""Master service for a local or Tailscale-connected multi-Agent workbench."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import secrets
import json
import math
import os
import shlex
import sys
import time
import uuid
import subprocess
import shutil
import socket
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from worker.plugin_loader import PLUGIN_ID_RE
from worker.pty_manager import CLI_NAMES

try:
    from .db import Database
    from .gui_bridge import (
        HEARTBEAT_TIMEOUT_SECONDS,
        build_audit_detail,
        hash_text,
        is_heartbeat_expired,
        is_loopback_host,
        normalize_job_result,
        redact_sensitive,
        validate_job_request,
        validate_register_payload,
    )
    from .orchestrator import Orchestrator
    from .pool import KeyPool, PoolCoolingError, PoolError, UpstreamError
    from worker.agent_runner import available_agent_backends, canonical_backend
except ImportError:
    from db import Database
    from gui_bridge import (
        HEARTBEAT_TIMEOUT_SECONDS,
        build_audit_detail,
        hash_text,
        is_heartbeat_expired,
        is_loopback_host,
        normalize_job_result,
        redact_sensitive,
        validate_job_request,
        validate_register_payload,
    )
    from orchestrator import Orchestrator
    from pool import KeyPool, PoolCoolingError, PoolError, UpstreamError
    from worker.agent_runner import available_agent_backends, canonical_backend


ROOT = Path(__file__).resolve().parent
BUILTIN_LOCAL_SLOTS = frozenset({"mac-codex", "mac-antigravity", "mac-gemini"})
_SLOT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,47}$")
_BACKEND_RE = re.compile(r"^(api|external_mcp|cli:[a-z0-9_-]+|mcp:[a-z0-9_-]+)$")


def _canonical_slot_display_name(
    slot_id: str,
    host_name: str,
    backend: str,
    default_backend: str = "",
    pinned_display_name: str = "",
) -> str:
    """Return a stable human-readable name without changing the slot id."""
    if pinned_display_name:
        return pinned_display_name

    sid = str(slot_id or "")
    lowered = sid.lower()
    backend_values = (str(backend or "").lower(), str(default_backend or "").lower())
    kind = ""
    if "mcp:codex-mac" in backend_values:
        kind = "cli"
    elif any(value.startswith("mcp:") for value in backend_values):
        kind = "gui"
    elif any(value.startswith("cli:") for value in backend_values):
        kind = "cli"
    elif any(value == "api" for value in backend_values):
        kind = "api"
    elif "coder" in lowered or "win" in lowered:
        kind = "gui"

    if lowered.startswith("mac-"):
        device = "mac"
    elif lowered.startswith("win-"):
        host_code = "".join(char for char in str(host_name or "").lower() if char.isalnum())
        device = f"win-{host_code[:3]}" if host_code else "win"
    else:
        device = lowered.split("-", 1)[0] if "-" in lowered else lowered

    agent_source = " ".join((lowered, *backend_values))
    agent = next((name for marker, name in (
        ("antigravity", "antigravity"), ("agy", "antigravity"), ("codex", "codex"),
        ("coder", "codex"), ("gemini", "gemini"), ("claude", "claude"),
        ("codebuddy", "codebuddy"),
    ) if marker in agent_source), "")
    if not agent or not kind:
        return sid
    return f"{device}-{agent}-{kind}"


def backend_catalog(slot: dict[str, Any] | None = None) -> dict[str, str]:
    """Merge built-ins with capabilities declared by an individual Worker.

    A remote Worker may have an installed control package that is absent from
    the Master host. The Master only routes the stable backend id, so it can
    still display and select that capability without importing the package.
    """
    rows: list[dict[str, Any]] = list(available_agent_backends())
    if slot:
        rows.extend(item for item in (slot.get("agent_backends") or []) if isinstance(item, dict))
    result: dict[str, str] = {}
    for item in rows:
        backend_id = str(item.get("id", "")).strip().lower()
        if backend_id:
            result.setdefault(backend_id, str(item.get("label") or backend_id))
    return result


def backend_from_worker_registration(message: dict[str, Any], advertised: list[dict[str, Any]] | None = None) -> str:
    requested = str(message.get("agent_backend") or message.get("agent_mode") or "").strip().lower()
    cli = str(message.get("agent_cli") or "").strip().lower()
    if requested == "cli" and cli:
        requested = f"cli:{cli}"
    advertised_ids = backend_catalog({"agent_backends": advertised or []})
    if requested in advertised_ids:
        return requested
    return canonical_backend(requested, cli)


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv(ROOT.parent / ".env")
load_dotenv(ROOT / ".env")

HUB_TOKEN = os.getenv("HUB_TOKEN", "")
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
WORKSPACE_ROOT = os.path.abspath(os.path.expanduser(os.getenv("WORKSPACE_ROOT", str(ROOT.parent))))
DB_SETTING = os.getenv("DB_PATH") or os.getenv("MASTER_DB") or str(ROOT / "data" / "master.db")
_db_path = Path(os.path.expanduser(DB_SETTING))
if not _db_path.is_absolute():
    _db_path = (ROOT.parent / _db_path) if str(_db_path).startswith("master/") else (ROOT / _db_path)
DB_PATH = str(_db_path.resolve())
API_KEYS = [x.strip() for x in os.getenv("API_KEYS", os.getenv("DEEPSEEK_KEYS", "")).split(",") if x.strip()]
API_BASE_URL = os.getenv("API_BASE_URL", os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")).rstrip("/")
ALLOWED_CHAT_BRAINS = {"codex", "gemini", "antigravity", "agy"}
ALLOWED_PERMISSION_MODES = {"review", "auto", "turbo"}


def _validated_permission_mode(value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "review"
    mode = str(value).strip().lower()
    if mode not in ALLOWED_PERMISSION_MODES:
        raise HTTPException(400, "permission_mode must be one of review, auto, turbo")
    return mode


def _build_cli_args(cli_bin: str, brain: str, prompt: str, permission_mode: str = "review") -> list[str]:
    mode = _validated_permission_mode(permission_mode)
    if brain == "codex":
        if mode == "review":
            return [cli_bin, "exec", "-s", "read-only", prompt]
        if mode == "auto":
            return [cli_bin, "exec", "-s", "workspace-write", prompt]
        return [cli_bin, "exec", "--dangerously-bypass-approvals-and-sandbox", prompt]
    if brain == "agy":
        args = [cli_bin, "-p", prompt, "--mode", "auto" if mode != "review" else "plan"]
        if mode == "turbo":
            args.append("--dangerously-skip-permissions")
        return args + ["--output-format", "text", "--print-timeout", "120s"]
    if brain == "gemini":
        return [cli_bin, "-p", prompt]
    raise ValueError(f"unsupported brain: {brain}")


# MCP client configuration is deliberately kept separate from the public API
# representation.  In particular, headers and environment mappings can carry
# credentials and are never returned or written to the audit database.
def _mcp_config_path() -> Path:
    return Path(os.path.expanduser(os.getenv("MCP_CONFIG_PATH", str(Path.home() / ".gemini" / "config" / "mcp_config.json"))))


def _mcp_servers_config() -> dict[str, dict[str, Any]]:
    path = _mcp_config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    servers = data.get("mcpServers", {}) if isinstance(data, dict) else {}
    if not isinstance(servers, dict):
        servers = {}
    bindings = data.get("slot_bindings") if isinstance(data, dict) else None
    # Only attach the environment credential to our own literal loopback URL.
    token = os.getenv("CODEX_MAC_TOKEN", "").strip()
    port = os.getenv("CODEX_MAC_PORT", "24782")
    if token and port.isascii() and port.isdigit() and len(port) <= 5 and 0 < int(port) <= 65535:
        servers.setdefault("codex-mac", {
            "url": f"http://127.0.0.1:{int(port)}/mcp",
            "headers": {"Authorization": f"Bearer {token}"}, "timeout_seconds": 200,
        })
    result = {}
    for name, config in servers.items():
        if isinstance(config, dict):
            if isinstance(bindings, dict) and name in bindings:
                config.setdefault("slot_bindings", bindings[name])
            result[name] = config
    return result


def _mcp_transport(config: dict[str, Any]) -> str:
    value = str(config.get("transport") or "").lower()
    return "http" if value in {"http", "sse", "streamable-http", "streamable_http"} or config.get("serverUrl") or config.get("url") else "stdio"


def _mcp_public_servers() -> list[dict[str, Any]]:
    result = []
    for name, config in _mcp_servers_config().items():
        transport = _mcp_transport(config)
        if transport == "http":
            raw_target = str(config.get("serverUrl") or config.get("url") or "")
            try:
                parts = urlsplit(raw_target)
                # Query strings and userinfo are common places for accidental
                # token leakage in hand-written MCP configs.
                target = urlunsplit((parts.scheme, parts.netloc.split("@")[-1], parts.path, "", ""))
            except ValueError:
                target = ""
        else:
            command = str(config.get("command") or "")
            target = Path(command).name if command else ""
        timeout = config.get("timeout_seconds", config.get("timeout", 60))
        try:
            timeout = max(1, min(3600, int(timeout)))
        except (TypeError, ValueError):
            timeout = 60
        result.append({"name": name, "transport": transport, "target": target, "timeout_seconds": timeout})
    return result


def _mcp_secrets(config: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("headers", "env"):
        mapping = config.get(key)
        if isinstance(mapping, dict):
            values.extend(str(value) for value in mapping.values() if value)
    try:
        url = urlsplit(str(config.get("serverUrl") or config.get("url") or ""))
        values.extend(v for _, v in parse_qsl(url.query) if v)
        if url.password:
            values.extend([url.password, unquote(url.password)])
    except ValueError:
        pass
    values.extend(v.split()[-1] for v in values.copy() if len(v.split()) > 1)
    return values


def _mcp_redact(value: Any, secrets: list[str] | None = None) -> Any:
    blocked = {"headers", "authorization", "env", "environment", "token", "api_key", "apikey"}
    secrets = [x for x in (secrets or []) if x]
    if isinstance(value, dict):
        return {str(k): ("[REDACTED]" if str(k).lower() in blocked else _mcp_redact(v, secrets)) for k, v in value.items() if str(k).lower() not in blocked}
    if isinstance(value, list):
        return [_mcp_redact(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
    return value


def _mcp_jsonrpc_payload(response: httpx.Response) -> Any:
    content_type = response.headers.get("content-type", "").lower()
    if "text/event-stream" in content_type or response.text.lstrip().startswith("data:"):
        chunks = []
        for line in response.text.splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data and data != "[DONE]":
                    chunks.append(data)
        if not chunks:
            return {}
        try:
            return json.loads(chunks[-1])
        except ValueError:
            return {"text": chunks[-1]}
    try:
        return response.json()
    except ValueError:
        return {"text": response.text}


async def _mcp_http_request(config: dict[str, Any], method: str, params: dict[str, Any] | None = None, session_id: str | None = None) -> tuple[Any, str | None]:
    url = str(config.get("serverUrl") or config.get("url") or "").strip()
    if not url:
        raise HTTPException(502, "MCP server URL is missing")
    headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()} if isinstance(config.get("headers"), dict) else {}
    headers.setdefault("Content-Type", "application/json")
    headers.setdefault("Accept", "application/json, text/event-stream")
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    try:
        seconds = int(config.get("timeoutSeconds", config.get("timeout_seconds", config.get("timeout", 60))))
    except (TypeError, ValueError):
        seconds = 60
    try:
        async with httpx.AsyncClient(timeout=max(1, min(3600, seconds)), trust_env=False) as client:
            response = await client.post(url, headers=headers, json={"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params or {}})
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "MCP upstream timed out") from exc
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "MCP upstream unavailable") from None
    if response.status_code >= 400:
        raise HTTPException(502, {"upstream_status": response.status_code})
    return _mcp_jsonrpc_payload(response), response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id") or session_id


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Match command words across shell chains, paths and common wrappers. This is
# a review heuristic, not a shell parser or a substitute for OS isolation.
_HIGH_RISK = re.compile(
    r"(?<![\w.-])(?:rm|del|erase|rmdir|rd|remove-item|reg|sc|schtasks|systemctl|"
    r"shutdown|restart(?:-computer|-service)?|stop-computer|reboot|poweroff|halt)"
    r"(?:\.exe)?(?=$|[\s;&|()<>/])"
    r"|\bgit(?:\.exe)?\s+(?:-[^;&|\n]*?\s+)?push\b"
    r"|\b(?:pip[\d.]*|npm|winget)(?:\.exe|\.cmd)?\s+(?:-[^;&|\n]*?\s+)?install\b"
    r"|\bnpm(?:\.cmd)?\s+(?:i|ci|add)\b", re.I)
_READ_ONLY = re.compile(
    r"(?:ls|dir|pwd|whoami|hostname|cat|type|head|tail|echo|date|uname|"
    r"git\s+(?:status|log|diff|show|rev-parse))(?:\s+.*)?", re.I)


def classify_command_risk(command: str) -> str:
    text = command.strip().replace('"', '').replace("'", "")
    if _HIGH_RISK.search(text):
        return "high_risk"
    if not re.search(r"[;&|<>\r\n`$]", text) and _READ_ONLY.fullmatch(text):
        return "read_only"
    return "normal"


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _hostname(value: Any) -> str:
    value = str(value or "").strip()
    try:
        return urlsplit(value if "://" in value else "//" + value).hostname or ""
    except ValueError:
        return ""


# Legacy deployments predate explicit bindings. Never apply this default to
# a public endpoint or override an explicit (even empty) binding.
_LEGACY_BINDINGS = {"codex-pc": "win-coder-2", "codex-mac": "mac-codex"}
_mcp_health: dict[str, tuple[str, str]] = {}


def _config_id(config: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def _matches_slot(name: str, config: dict[str, Any], slot: dict[str, Any]) -> bool:
    host = _hostname(config.get("serverUrl") or config.get("url"))
    if not host or _mcp_transport(config) != "http":
        return False
    sid = slot.get("slot_id")
    try:
        overrides = json.loads(os.getenv("MCP_SLOT_BINDINGS", "{}"))
    except ValueError:
        return False
    bindings = overrides.get(name, config.get("slot_bindings")) if isinstance(overrides, dict) else None
    if bindings is not None:
        return sid in bindings if isinstance(bindings, list) else sid == bindings
    if name == "codex-mac":
        return sid == _LEGACY_BINDINGS[name] and host in {"127.0.0.1", "localhost"}
    if host in {_hostname(slot.get(k)) for k in ("host_name", "hostname", "host", "url", "ip", "peer_host")}:
        return True
    try:
        return bool(sid and sid == _LEGACY_BINDINGS.get(name)
                    and ipaddress.ip_address(host) in ipaddress.ip_network("100.64.0.0/10"))
    except ValueError:
        return False


def effective_backends(slot: dict[str, Any], providers=None) -> list[dict[str, Any]]:
    """Use only this Worker's declarations. Old id/label rows remain selectable."""
    rows = {}
    for item in slot.get("agent_backends") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("id", "")).lower()
        if not key.startswith("cli:"):
            continue
        installed = item.get("installed", True)
        auth = item.get("auth_ok")
        ready = bool(installed and auth is not False and item.get("available", True))
        reason = "未安装" if not installed else "缺认证" if auth is False else "不可用"
        rows[key] = dict(item, id=key, kind="cli", installed=installed, available=ready,
                         status_reason="" if ready else item.get("status_reason") or reason)
    role = slot.get("role", "general")
    providers = state.pool.status() if providers is None else providers
    ready = any(p.get("available") and p.get("enabled", True)
                and (role == "general" or p.get("role_scope", "all") in ("", "*", "all", role))
                for p in providers)
    rows["api"] = dict(id="api", label="API 号卡池", kind="api", available=ready,
                       status_reason="" if ready else "无可用号卡")
    if role in {"planner", "reviewer"}:
        rows["external_mcp"] = dict(id="external_mcp", label="外部 MCP 接管", kind="external",
                                    available=True, status_reason="")
    for name, config in _mcp_servers_config().items():
        if not _matches_slot(name, config, slot):
            continue
        fingerprint, reason = _mcp_health.get(name, ("", ""))
        if fingerprint != _config_id(config):
            reason = ""
        if config.get("disabled") or config.get("enabled") is False:
            reason = "服务已禁用"
        key = "mcp:" + name
        rows[key] = dict(id=key, label=f"{name} (MCP · 仅询问/状态)", kind="mcp",
                         available=not reason, status_reason=reason)
    priority = {"mcp": 0, "cli": 2, "api": 3}
    best = min((r for r in rows.values() if r["available"] and r["kind"] in priority),
               key=lambda r: 1 if r["id"] == "cli:codex" else priority[r["kind"]], default=None)
    for row in rows.values():
        row["recommended"] = row is best
    affinity = _recommended_backend(list(rows.values()), slot.get("slot_id"))
    sid = str(slot.get("slot_id") or "").lower()
    if sid and ("gemini" in sid or "antigravity" in sid):
        for row in rows.values():
            row["recommended"] = row["id"] == affinity if affinity else row["id"] == "api" and row["available"]
    elif affinity:
        for row in rows.values():
            row["recommended"] = row["id"] == affinity
    return list(rows.values())


def _requested_backend(payload: dict[str, Any]) -> str:
    key = str(payload.get("agent_backend") or payload.get("backend") or payload.get("agent_mode") or "").strip()
    if key.startswith("mcp:"):
        return key
    key = key.lower()
    if key == "cli":
        return "cli:" + str(payload.get("agent_cli") or "aider").strip().lower()
    return "api" if key == "internal" else key


def _set_backend(slot, backend):
    slot["agent_backend"] = backend
    slot["agent_mode"] = "cli" if backend.startswith("cli:") else backend
    slot["agent_cli"] = backend[4:] if backend.startswith("cli:") else ""


def _recommended_backend(rows, slot_id=None):
    sid = str(slot_id or "").lower()
    available = {row["id"] for row in rows if row.get("available")}
    if "gemini" in sid:
        return "cli:gemini" if "cli:gemini" in available else None
    if "antigravity" in sid:
        return "cli:agy" if "cli:agy" in available else None
    if "codex" in sid:
        mcp = next((row["id"] for row in rows
                    if row.get("available") and row.get("kind") == "mcp"
                    and (row["id"] in {"mcp:codex-mac", "mcp:codex-pc"} or row.get("recommended"))), None)
        return mcp or ("cli:codex" if "cli:codex" in available else None)
    return next((row["id"] for row in rows if row["recommended"]), None)


def _dispatch_backend(slot, payload, kinds):
    rows = effective_backends(slot)
    backend = _requested_backend(payload)
    if not backend:
        selected = _requested_backend(slot)
        # A raw Worker registration has no separate default yet. Validate its
        # declared selection before allowing dispatch through that slot.
        if selected and "default_backend" not in slot and not slot.get("manual_backend"):
            _require_backend(rows, selected, kinds)
        backend = selected if slot.get("manual_backend") else _recommended_backend(rows, slot.get("slot_id")) or slot.get("default_backend", selected)
    if backend:
        _require_backend(rows, backend, kinds)
    return backend


def _require_backend(rows, key, kinds):
    row = next((r for r in rows if r["id"] == key), None)
    if not row or row["kind"] not in kinds:
        raise HTTPException(400, "invalid agent backend")
    if not row["available"]:
        raise HTTPException(400, row["status_reason"])


class HubOrchestrator(Orchestrator):
    @staticmethod
    def _slot_supports_backend(slot, requested):
        # Filter before the scheduler picks the first idle candidate.
        key = _requested_backend({"agent_backend": requested}) or _requested_backend(slot) or slot.get("default_backend", "")
        return not key or any(r["id"] == key and r["available"] and r["kind"] in {"api", "cli"}
                   for r in slot["effective_backends"])


PTY_ACTIVE = ("starting", "running")
PTY_BACKENDS = {"cli:" + name for name in CLI_NAMES}


class HubState:
    def __init__(self) -> None:
        self.db = Database(DB_PATH)
        self.db.mark_stale_gui_state_offline()
        # The SQLite-backed provider loader makes CRUD changes effective on the
        # next request without restarting Master. The constructor remains
        # compatible with the legacy API_KEYS/API_BASE_URL fallback.
        self.pool = KeyPool(db=self.db, keys=API_KEYS, base_url=API_BASE_URL, cooldown_seconds=60.0)
        self.slots: dict[str, dict[str, Any]] = {}
        self.local_workers: dict[str, subprocess.Popen] = {}
        self.db.stop_stale_pty_sessions()
        self.db.mark_stale_tasks_interrupted()
        self.pty_sessions: dict[str, dict[str, dict]] = {}
        self.pty_session_buffers: dict[tuple[str, str], bytes] = {}
        self.pty_session_raw_buffers: dict[tuple[str, str], bytes] = {}
        self.pty_session_seq: dict[tuple[str, str], int] = {}
        self.pty_flush_at: dict[tuple[str, str], float] = {}
        self.pty_states = {}
        self.pty_buffers = {}
        self.pty_raw_buffers = {}
        self.pty_seq = {}
        self.pending_rpcs: dict[str, asyncio.Future] = {}
        self.dashboard_clients: set[WebSocket] = set()
        self.command_approvals: dict[str, dict[str, Any]] = {}
        self.active_cli_locks: dict[str, dict[str, Any]] = {}
        self.gui_bridge_sockets: dict[str, WebSocket] = {}
        self.gui_bridge_last_seen: dict[str, float] = {}
        self.gui_job_waiters: dict[str, asyncio.Future] = {}
        self.active_gui_locks: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()
        self.orchestrator = HubOrchestrator(self.db, self.find_slots, self.dispatch_agent_task, self.broadcast)

    def public_slot(self, slot: dict[str, Any]) -> dict[str, Any]:
        public = {k: v for k, v in slot.items() if k not in {"ws", "logs", "peer_host"}}
        binding = self.db.get_node_binding(slot.get("slot_id", "")) or {}
        pinned_display_name = str(binding.get("display_name") or "")
        public.update({"pinned_role": binding.get("role", ""), "pinned_backend": binding.get("backend", ""), "display_name": pinned_display_name or _canonical_slot_display_name(slot.get("slot_id", ""), slot.get("host_name", ""), slot.get("agent_backend", ""), slot.get("default_backend", "")), "is_default_planner": bool(binding.get("is_default_planner", 0)), "spawn_local": bool(binding.get("spawn_local", 0))})
        peer_host = slot.get("peer_host", "")
        try:
            if ipaddress.ip_address(peer_host) in ipaddress.ip_network("100.64.0.0/10"):
                public["tailscale_ip"] = peer_host
            else:
                public["tailscale_ip"] = ""
        except ValueError:
            public["tailscale_ip"] = ""
        rows = effective_backends(slot, self.pool.status())
        public["effective_backends"] = rows
        public["pty_backends"] = sorted(PTY_BACKENDS)
        recommended = _recommended_backend(rows, slot.get("slot_id"))
        public["recommended_backend"] = recommended or slot.get("default_backend")
        if not public["recommended_backend"] and any(row["id"] == "api" and row.get("available") for row in rows):
            public["recommended_backend"] = "api"
        # Read-only PTY summary lets the dashboard render live tags immediately.
        info = dict(self.pty_states.get(slot.get("slot_id"), {"status": "stopped", "session_id": None}))
        public["pty_status"] = {"status": info.get("status", "stopped"), "session_id": info.get("session_id"), "transport": info.get("transport"), "backend": info.get("backend"), "error": info.get("error"), "cwd": info.get("cwd", ""), "branch": info.get("branch", "")}
        public["pty_status"]["active_count"] = self.active_pty_count(slot.get("slot_id"))
        if not slot.get("manual_backend"):
            _set_backend(public, public["recommended_backend"] or slot.get("default_backend") or _requested_backend(slot))
        if slot.get("logs"):
            public["logs"] = list(slot["logs"])[-200:]
        return public

    def find_slots(self, role: str, idle_only: bool = True) -> list[dict[str, Any]]:
        values = []
        for slot in self.slots.values():
            if role not in {"general", slot.get("role", "general")} and slot.get("role") != "general":
                continue
            if idle_only and (slot.get("status") != "idle" or not slot.get("ws")):
                continue
            values.append(self.public_slot(slot))
        return values

    def snapshot(self) -> dict[str, Any]:
        providers = self.pool.status()
        slots = [self.public_slot(x) for x in self.slots.values()]
        known_slot_ids = {str(item.get("slot_id") or "") for item in self.slots.values()}
        for device in self.db.list_devices():
            slot_id = str(device.get("slot_id") or "")
            if not slot_id or slot_id in known_slot_ids:
                continue
            if device.get("status") == "revoked" or slot_id.startswith("local-"):
                continue
            binding = self.db.get_node_binding(slot_id)
            if not binding and slot_id in {"mac-gemini", "mac-codex-2", "win-yl"}:
                continue
            binding = binding or {}
            backend = str(binding.get("backend") or "")
            role = str(binding.get("role") or "general")
            offline = {
                "device_id": device.get("device_id", ""),
                "slot_id": slot_id,
                "host_name": device.get("host_name", ""),
                "worker_version": device.get("worker_version", ""),
                "last_seen": device.get("last_seen"),
                "capabilities": device.get("capabilities") or [],
                "role": role,
                "agent_backend": backend,
                "backend": backend,
                "default_backend": backend,
                "effective_backends": [],
                "status": "offline",
                "display_name": str(binding.get("display_name") or _canonical_slot_display_name(slot_id, device.get("host_name", ""), backend, backend)),
                "tailscale_ip": "",
            }
            slots.append(offline)
            known_slot_ids.add(slot_id)
        return {
            "type": "snapshot",
            "slots": slots,
            "keys": providers,
            "pool": providers,
            "providers": providers,
            "pipelines": self.orchestrator.list_pipelines(100),
            "approvals": self.list_approvals(),
            "backends": [{"id": key, "label": label} for key, label in all_backend_catalog().items()],
        }

    async def broadcast(self, event: dict[str, Any]) -> None:
        message = json.dumps(event, ensure_ascii=False)
        dead = []
        for ws in list(self.dashboard_clients):
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.dashboard_clients.discard(ws)

    async def slot_update(self, slot: dict[str, Any]) -> None:
        await self.broadcast({"type": "slot_update", "slot": self.public_slot(slot)})

    def _release_gui_lock(self, job_id: str) -> None:
        self.active_gui_locks.pop(str(job_id), None)

    def _acquire_gui_lock(self, account_id: str | None, account_group_id: str | None,
                          platform: str, app_profile: str, job_id: str,
                          timeout_seconds: int) -> tuple[bool, str]:
        """Acquire the in-memory lease shared by CLI and GUI dispatch paths."""
        now = time.time()
        self._sweep_expired_gui_state(now=now)
        aid = str(account_id or "").strip()
        group = str(account_group_id or "").strip()
        if aid and not group:
            account = self.db.get_cli_account(aid)
            if account:
                group = str(account.get("account_group_id") or "").strip()

        def conflicts(other: dict[str, Any]) -> bool:
            other_aid = str(other.get("account_id") or "")
            other_group = str(other.get("account_group_id") or "")
            return bool((aid and other_aid == aid) or (group and other_group == group))

        for lock in self.active_cli_locks.values():
            if conflicts(lock):
                return False, "账号或账号组正在执行 CLI 任务，请等待完成后重试。"
        for lock in self.active_gui_locks.values():
            if float(lock.get("expires_at", 0) or 0) > now and conflicts(lock):
                return False, "GUI 任务正在使用该账号组，请等待完成后重试。"

        # A CLI account with shares_gui_account=true is part of the same GUI
        # lock domain even when the caller only supplied the group id.
        if group:
            for account in self.db.list_cli_accounts():
                if not account.get("shares_gui_account") or str(account.get("account_group_id") or "") != group:
                    continue
                cli_id = str(account.get("id") or "")
                if cli_id in self.active_cli_locks:
                    return False, "账号组正在执行 CLI 任务，请等待完成后重试。"

        self.active_gui_locks[str(job_id)] = {
            "job_id": str(job_id), "account_id": aid, "account_group_id": group,
            "platform": str(platform or ""), "app_profile": str(app_profile or ""),
            "expires_at": now + max(10, int(timeout_seconds or 300)), "started_at": now,
        }
        return True, ""

    def _sweep_expired_gui_state(self, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        for job_id, lock in list(self.active_gui_locks.items()):
            if float(lock.get("expires_at", 0) or 0) <= now:
                self._release_gui_lock(job_id)
        for bridge in self.db.list_gui_bridges():
            bid = str(bridge.get("bridge_id") or "")
            if bridge.get("status") not in {"online", "busy", "connected"}:
                continue
            last_seen = self.gui_bridge_last_seen.get(bid, bridge.get("last_seen"))
            try:
                expired = is_heartbeat_expired(float(last_seen), now=now)
            except (TypeError, ValueError):
                expired = True
            if not expired:
                continue
            self.db.set_gui_bridge_status(bid, "offline", active_job_id="", last_error="heartbeat timeout", last_seen=last_seen)
            self.gui_bridge_last_seen.pop(bid, None)
            self.gui_bridge_sockets.pop(bid, None)
            for job in self.db.list_gui_jobs_by_bridge(bid):
                if job.get("status") in {"queued", "pending_approval", "accepted", "running"}:
                    self.db.update_gui_job(job["job_id"], status="failed", error_code="bridge_shutdown",
                                           error_message="Bridge heartbeat expired", retryable=True,
                                           finished_at=now)
                    self._release_gui_lock(job["job_id"])

    async def dispatch_gui_job(self, job: dict[str, Any]) -> bool:
        bridge_id = str(job.get("bridge_id") or "")
        ws = self.gui_bridge_sockets.get(bridge_id)
        bridge = self.db.get_gui_bridge(bridge_id)
        if not ws or not bridge or bridge.get("status") not in {"online", "busy", "connected"}:
            return False
        payload = {
            "job_id": job.get("job_id"), "bridge_id": bridge_id,
            "target": {"app_profile": job.get("app_profile")},
            "prompt": job.get("_prompt", ""),
            "permission_mode": job.get("permission_mode", "review"),
            "requires_user_approval": bool(job.get("requires_user_approval")),
            "timeout_seconds": job.get("timeout_seconds", 300),
            "idempotency_key": job.get("idempotency_key"),
            "external_session_id": job.get("external_session_id") or None,
            "account_id": job.get("account_id") or None,
            "account_group_id": job.get("account_group_id") or None,
        }
        # The private prompt is only sent over the authenticated loopback
        # socket. It is never copied into DB audit detail or public job data.
        try:
            await ws.send_json({
                "type": "gui_job", "protocol_version": "1.0", "message_id": uuid.uuid4().hex,
                "sent_at": time.time(), "payload": payload,
            })
            self.db.set_gui_bridge_status(bridge_id, "busy", active_job_id=str(job.get("job_id") or ""), last_seen=time.time())
            return True
        except Exception:
            self.gui_bridge_sockets.pop(bridge_id, None)
            self.db.set_gui_bridge_status(bridge_id, "offline", active_job_id="", last_error="send failed")
            return False

    async def dispatch_agent_task(self, slot_public: dict[str, Any], task_id: str, kind: str, payload: dict[str, Any]) -> bool:
        slot_id = slot_public.get("slot_id", "")
        async with self.lock:
            slot = self.slots.get(slot_id)
            if not slot or slot.get("status") != "idle" or not slot.get("ws"):
                return False
            try:
                backend = _dispatch_backend(slot, payload, {"api", "cli"})
            except HTTPException:
                return False
            slot.update({
                "status": "busy",
                "current_task_id": task_id,
                "current_stage": kind,
                "current_command": f"agent:{kind}",
                "started_at": time.time(),
            })
            effective_payload = dict(payload)
            effective_payload.update(agent_backend=backend,
                                     agent_mode="cli" if backend.startswith("cli:") else backend,
                                     agent_cli=backend[4:] if backend.startswith("cli:") else "")
            try:
                await slot["ws"].send_text(json.dumps({
                    "type": "run_task",
                    "task_id": task_id,
                    "kind": "agent",
                    "mode": "agent",
                    "role": kind,
                    "agent_kind": kind,
                    "subdir": effective_payload.get("repo_path", ""),
                    "command": "",
                    "payload": effective_payload,
                }, ensure_ascii=False))
            except Exception:
                slot.update({"ws": None, "status": "offline", "current_task_id": None, "current_stage": "", "current_command": ""})
                await self.slot_update(slot)
                return False
        await self.slot_update(slot)
        self._create_generic_task(task_id, slot_id, f"agent:{kind}")
        return True

    def _create_generic_task(self, task_id: str, slot_id: str, command: str) -> None:
        try:
            self.db.create_task(task_id=task_id, slot_id=slot_id, command=command, status="running")
        except TypeError:
            try:
                self.db.create_task(task_id, slot_id, command, status="running")
            except Exception:
                pass
        except Exception:
            pass

    def list_approvals(self):
        return self.orchestrator.list_approvals() + list(self.command_approvals.values())

    def idle_slot(self, slot_id):
        slot = self.slots.get(slot_id)
        if not slot or slot.get("status") != "idle" or not slot.get("ws"):
            raise HTTPException(409, "slot is not online and idle")
        return slot

    async def dispatch_command(self, slot_id: str, command: str, subdir: str = "", operator: str = "operator", timeout_seconds: int | None = None):
        command = str(command or "").strip()
        if not command:
            raise HTTPException(400, "command is required")
        if timeout_seconds is not None and (type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600):
            raise HTTPException(400, "timeout_seconds must be an integer between 1 and 3600")
        task_id = uuid.uuid4().hex
        risk = classify_command_risk(command)
        async with self.lock:
            slot = self.idle_slot(slot_id)
            device_id = slot["device_id"]
            if risk == "high_risk":
                approval = {
                    "approval_id": task_id, "subtask_id": task_id, "task_id": task_id,
                    "kind": "command", "status": "pending", "risk": risk, "created_at": time.time(),
                    "slot_id": slot_id, "device_id": device_id, "command": command, "subdir": subdir,
                    "timeout_seconds": timeout_seconds,
                    "subtask": {"title": command, "files": []},
                    "reason": f"高风险命令 · 设备 {device_id} · 槽位 {slot_id} · 目录 {subdir or '.'}",
                }
                self.db.audit("approval_requested", device_id, slot_id, task_id, risk, json.dumps({"command": command, "timeout_seconds": timeout_seconds}, ensure_ascii=False), operator)
                self.command_approvals[task_id] = approval
            else:
                result = await self._send_command(slot, task_id, command, subdir, risk, operator, timeout_seconds)
        if risk == "high_risk":
            await self.broadcast({"type": "approval_required", "approval": approval})
            return JSONResponse({**approval, "status": "pending_approval"}, status_code=202)
        await self.slot_update(slot)
        return result

    async def _send_command(self, slot, task_id, command, subdir, risk, operator="operator", timeout_seconds=None):
        # Caller holds the slot lock through the send.
        slot_id = slot["slot_id"]
        self.db.create_task(slot_id, command, subdir, task_id, status="running")
        self.db.audit("command_dispatch", slot["device_id"], slot_id, task_id, risk, json.dumps({"command": command, "timeout_seconds": timeout_seconds}, ensure_ascii=False), operator)
        slot.update({"status": "busy", "current_task_id": task_id, "current_stage": "command",
                     "current_command": command, "started_at": time.time()})
        try:
            message = {"type": "run_task", "task_id": task_id, "kind": "command", "subdir": subdir or "", "command": command}
            if timeout_seconds is not None:
                message["timeout_seconds"] = timeout_seconds
            await slot["ws"].send_json(message)
        except Exception as exc:
            self.db.audit("command_send_failed", slot["device_id"], slot_id, task_id, risk)
            await self.disconnect_worker(slot["ws"], slot_id)
            raise HTTPException(502, "worker send failed") from exc
        result = {"task_id": task_id, "slot_id": slot_id, "command": command, "status": "running"}
        if timeout_seconds is not None:
            result["timeout_seconds"] = timeout_seconds
        return result

    async def resolve_approval(self, sid, decision, feedback):
        decision = decision.strip().lower()
        async with self.lock:
            item = self.command_approvals.get(sid)
            if item:
                approved = decision in {"approve", "approved", "pass"}
                if not approved and decision not in {"reject", "rework", "terminate", "kill"}:
                    raise HTTPException(400, "invalid approval decision")
                if approved:
                    slot = self.idle_slot(item["slot_id"])
                    if slot["device_id"] != item["device_id"]:
                        raise HTTPException(409, "device changed")
                # Consume before the first await. Never retry an ambiguous send.
                self.command_approvals.pop(sid)
                status = "approved" if approved else "rejected"
                item = {**item, "status": status, "decision": decision, "feedback": feedback,
                        "resolved_at": time.time()}
                self.db.audit("command_" + status, item["device_id"], item["slot_id"], sid, item["risk"], feedback)
                if approved:
                    await self._send_command(slot, sid, item["command"], item["subdir"], item["risk"], timeout_seconds=item.get("timeout_seconds"))
        if not item:
            item = await self.orchestrator.resolve_approval(sid, decision, feedback)
            self.db.audit("pipeline_approval", task_id=sid, detail=decision)
        else:
            await self.broadcast({"type": "approval_resolved", "approval": item})
            if approved:
                await self.slot_update(slot)
        return item

    async def handle_worker_message(self, ws: WebSocket, msg: dict[str, Any], registered: Optional[str]) -> Optional[str]:
        kind = msg.get("type")
        if kind == "register":
            slot_id = str(msg.get("slot_id", "")).strip()
            if not slot_id:
                await ws.send_json({"type": "error", "error": "slot_id is required"})
                return registered
            role = str(msg.get("role", "general"))
            if role not in {"planner", "coder", "reviewer", "general"}:
                role = "general"
            async with self.lock:
                binding = self.db.get_node_binding(slot_id)
                device_id = str(msg.get("device_id") or slot_id).strip()
                if binding and binding.get("device_id") and binding["device_id"] != device_id:
                    raise HTTPException(403, "slot binding belongs to another device")
                if binding:
                    role = binding["role"]
                existing = self.db.list_devices(device_id=device_id)
                owner = self.db.list_devices(slot_id=slot_id)
                token = token_from_request(ws)
                if (registered or not device_id or "/" in device_id or device_id in {".", ".."}
                        or (existing and (existing[0]["status"] != "active" or existing[0]["slot_id"] != slot_id))
                        or (owner and owner[0]["device_id"] != device_id)
                        or (token != HUB_TOKEN and self.db.device_by_token(token_digest(token or "")) != device_id)):
                    raise HTTPException(403, "device registration denied")
                if binding and not binding.get("device_id"):
                    self.db.upsert_node_binding(slot_id, role=binding["role"], backend=binding["backend"], device_id=device_id, display_name=binding["display_name"], workspace=binding["workspace"], is_default_planner=bool(binding["is_default_planner"]), spawn_local=bool(binding["spawn_local"]))
                self.db.register_device(device_id, slot_id, msg)
                self.db.audit("device_registered", device_id, slot_id)
                old = self.slots.get(slot_id)
                if old and old.get("ws") and old.get("ws") is not ws:
                    try:
                        await old["ws"].close(code=4002, reason="slot replaced")
                    except Exception:
                        pass
                await self._terminal_offline(slot_id)
                slot = old or {"slot_id": slot_id, "logs": deque(maxlen=1000)}
                agent_backends = msg.get("agent_backends") or []
                default_backend = backend_from_worker_registration(msg, agent_backends)
                slot.update({
                    "slot_id": slot_id,
                    "device_id": device_id,
                    "peer_host": getattr(getattr(ws, "client", None), "host", ""),
                    "host_name": msg.get("host_name", msg.get("hostname", "")),
                    "role": role,
                    "workspace": msg.get("workspace", ""),
                    "status": "idle",
                    "current_task_id": None,
                    "current_stage": "",
                    "current_command": "",
                    "connected_at": iso_now(),
                    "last_seen": time.time(),
                    "ws": ws,
                    "default_backend": default_backend,
                    "agent_backends": agent_backends,
                    "agent_plugins": msg.get("agent_plugins") or [],
                    "worker_version": msg.get("worker_version", ""),
                    "pty_shell": msg.get("pty_shell") is True,
                    "capabilities": msg.get("capabilities") or [],
                    "plugin_versions": msg.get("plugin_versions") or {},
                })
                if binding and binding.get("backend"):
                    slot["manual_backend"] = True
                    _set_backend(slot, binding["backend"])
                if not slot.get("manual_backend"):
                    rows = effective_backends(slot, self.pool.status())
                    _set_backend(slot, _recommended_backend(rows, slot.get("slot_id")) or default_backend)
                self.slots[slot_id] = slot
            await ws.send_json({"type": "registered", "slot_id": slot_id, "server_time": iso_now()})
            await self.slot_update(slot)
            await self.orchestrator.on_slot_available(slot_id)
            return slot_id
        if not registered:
            await ws.send_json({"type": "error", "error": "register is required first"})
            return registered
        slot = self.slots.get(registered)
        if not slot or slot.get("ws") is not ws:
            return registered
        slot["last_seen"] = time.time()
        if kind in ("pty_output", "pty_state"):
            await self._terminal_event(registered, msg)
            return registered
        if kind == "rpc_reply":
            request_id = str(msg.get("request_id") or "")
            future = self.pending_rpcs.pop(request_id, None)
            if future is not None and not future.done():
                future.set_result(msg)
            return registered
        if kind == "heartbeat":
            self.db.touch_device(slot["device_id"])
            await ws.send_json({"type": "heartbeat_ack", "server_time": iso_now()})
            return registered
        if kind == "log":
            task_id = str(msg.get("task_id", ""))
            stream = str(msg.get("stream", "stdout"))
            line = str(msg.get("line", ""))
            slot.setdefault("logs", deque(maxlen=1000)).append({"ts": iso_now(), "stream": stream, "line": line})
            try:
                assignment = self.orchestrator.assignments.get(task_id, {})
                self.db.append_log(assignment.get("pipeline_id"), assignment.get("subtask_id"), registered, stream, line)
            except Exception:
                pass
            await self.broadcast({"type": "log", "slot_id": registered, "task_id": task_id, "stream": stream, "line": line, "phase": msg.get("phase", msg.get("stage", "")), "role": msg.get("role", slot.get("role", "general"))})
            return registered
        if kind == "task_done":
            task_id = str(msg.get("task_id", ""))
            if task_id != slot.get("current_task_id"):
                return registered
            status = str(msg.get("status", "succeeded"))
            exit_code = msg.get("exit_code")
            result = msg.get("result")
            output = str(msg.get("output", ""))
            if slot.get("current_task_id") == task_id:
                slot.update({"status": "idle", "current_task_id": None, "current_stage": "", "current_command": "", "finished_at": time.time()})
            try:
                self.db.update_task(task_id, status=status, exit_code=exit_code, finished_at=time.time(), error="", result=json.dumps(result, ensure_ascii=False) if isinstance(result, (dict, list)) else str(result or output))
            except Exception:
                pass
            await self.broadcast({"type": "task_done", "slot_id": registered, "task_id": task_id, "status": status, "exit_code": exit_code, "result": result, "output": output, "slot": self.public_slot(slot)})
            await self.slot_update(slot)
            await self.orchestrator.handle_task_done(task_id, registered, status, exit_code, result, output)
            await self.orchestrator.on_slot_available(registered)
            return registered
        await ws.send_json({"type": "error", "error": f"unknown message type: {kind}"})
        return registered

    def active_pty_count(self, slot_id):
        sessions = self.pty_sessions.get(slot_id)
        if not sessions:
            return int(self.pty_states.get(slot_id, {}).get("status") in PTY_ACTIVE)
        return sum(info["status"] in PTY_ACTIVE for info in sessions.values())

    def _mirror_pty(self, slot_id, info):
        # Keep legacy controls on the newest active session even when a sibling emits output.
        sessions = self.pty_sessions[slot_id]
        latest = next((item for item in reversed(sessions.values()) if item["status"] in PTY_ACTIVE), info)
        key = slot_id, latest["session_id"]
        self.pty_states[slot_id] = latest
        self.pty_buffers[slot_id] = self.pty_session_buffers[key]
        self.pty_raw_buffers[slot_id] = self.pty_session_raw_buffers[key]
        self.pty_seq[slot_id] = self.pty_session_seq[key]

    def _trim_pty_history(self, slot_id):
        # Older completed sessions remain available through SQLite.
        sessions = self.pty_sessions[slot_id]
        if len(sessions) <= 50:
            return
        finished = sorted((info for info in sessions.values() if info["status"] not in PTY_ACTIVE),
                          key=lambda info: info["updated_at"], reverse=True)
        for info in finished[50:]:
            sid = info["session_id"]
            del sessions[sid]
            for cache in (self.pty_session_buffers, self.pty_session_raw_buffers,
                          self.pty_session_seq, self.pty_flush_at):
                cache.pop((slot_id, sid), None)

    def _persist_pty(self, key, info):
        self.db.upsert_pty_session(info, self.pty_session_buffers[key].decode("utf8", "ignore"),
                                   self.pty_session_raw_buffers[key].decode("utf8", "ignore"))

    async def _terminal_event(self, slot_id, msg):
        sid = msg.get("session_id")
        if not isinstance(sid, str):
            return
        current = self.pty_sessions.get(slot_id, {}).get(sid)
        if not current or current["status"] not in PTY_ACTIVE:
            return
        key = slot_id, sid
        seq = self.pty_session_seq[key] + 1
        event = dict(type=msg["type"], slot_id=slot_id, session_id=sid, seq=seq)
        if msg["type"] == "pty_output":
            data = msg.get("data", "")
            text = msg.get("text", data)
            if not isinstance(data, str) or not isinstance(text, str):
                return
            self.pty_session_raw_buffers[key] = (self.pty_session_raw_buffers[key] + data.encode("utf8", "ignore"))[-131072:]
            self.pty_session_buffers[key] = (self.pty_session_buffers[key] + text.encode("utf8", "ignore"))[-65536:]
            event.update(data=data, text=text, ts=msg.get("ts", time.time()))
        else:
            if msg.get("status") not in ("running", "failed", "stopped"):
                return
            code = msg.get("exit_code")
            event.update(backend=current["backend"], status=msg["status"],
                         exit_code=code if type(code) is int and -(2**63) <= code < 2**63 else None)
            for name in ("cwd", "branch", "error", "transport"):
                event[name] = str(msg.get(name, current.get(name)) or "")[:4096]
            current.update(event)
            event["active_count"] = self.active_pty_count(slot_id)
        current["updated_at"] = time.time()
        self.pty_session_seq[key] = seq
        self._mirror_pty(slot_id, current)
        now = time.monotonic()
        if msg["type"] == "pty_state":
            self._persist_pty(key, current)
            if current["status"] not in PTY_ACTIVE:
                self._trim_pty_history(slot_id)
        elif key not in self.pty_flush_at or now - self.pty_flush_at[key] >= 2.0:
            self._persist_pty(key, current)
            self.pty_flush_at[key] = now
        await self.broadcast(event)

    async def _terminal_offline(self, slot_id):
        for request_id, future in list(self.pending_rpcs.items()):
            if getattr(future, "slot_id", None) == slot_id:
                self.pending_rpcs.pop(request_id, None)
                if not future.done():
                    future.cancel()
        for info in list(self.pty_sessions.get(slot_id, {}).values()):
            if info["status"] in PTY_ACTIVE:
                await self._terminal_event(slot_id, dict(info, type="pty_state",
                                                         status="stopped", error="Worker 已断开"))

    async def disconnect_worker(self, ws: WebSocket, registered: Optional[str]) -> None:
        if not registered:
            return
        slot = self.slots.get(registered)
        if not slot or slot.get("ws") is not ws:
            return
        for request_id, future in list(self.pending_rpcs.items()):
            if getattr(future, "slot_id", None) == registered:
                self.pending_rpcs.pop(request_id, None)
                if not future.done():
                    future.cancel()
        task_id = slot.get("current_task_id")
        if task_id:
            try:
                self.db.update_task(task_id, status="worker_disconnected", exit_code=-1, finished_at=time.time())
            except Exception:
                pass
        slot.update({"ws": None, "status": "offline", "current_task_id": None, "current_stage": "", "current_command": ""})
        await self._terminal_offline(registered)
        await self.slot_update(slot)


state = HubState()


def all_backend_catalog() -> dict[str, str]:
    catalog = backend_catalog()
    for slot in state.slots.values():
        catalog.update({key: value for key, value in backend_catalog(slot).items() if key not in catalog})
    return catalog


def token_from_request(request: Request | WebSocket) -> Optional[str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.query_params.get("token")


def verify_token(token: Optional[str]) -> None:
    if not HUB_TOKEN:
        raise HTTPException(503, "HUB_TOKEN is not configured")
    if token != HUB_TOKEN:
        raise HTTPException(401, "invalid HUB_TOKEN")

def _resolve_binding_workspace(subdir: str) -> str:
    base = Path(os.getenv("LOCAL_WORKSPACE", str(ROOT.parent))).expanduser().resolve()
    value = str(subdir or "").strip()
    if not value:
        return str(base)
    candidate = Path(value)
    if candidate.is_absolute():
        raise HTTPException(400, "无效工作子目录")
    try:
        target = (base / candidate).resolve()
        target.relative_to(base)
        return str(target)
    except ValueError as exc:
        raise HTTPException(400, "无效工作子目录") from exc

def _worker_ws_url() -> str:
    value = os.getenv("MASTER_WORKER_WS")
    if value:
        value = value.rstrip("/")
        return value if value.endswith("/ws/worker") else value + "/ws/worker"
    value = os.getenv("MASTER_HTTP_URL")
    if value:
        parts = urlsplit(value)
        scheme = "wss" if parts.scheme == "https" else "ws"
        return f"{scheme}://{parts.netloc}{parts.path.rstrip('/')}/ws/worker"
    return f"ws://127.0.0.1:{int(os.getenv('PORT', '8000'))}/ws/worker"

def _spawn_local_worker(slot_id: str, role: str, backend: str, workspace: str) -> subprocess.Popen:
    env = os.environ.copy(); env.pop("CODEX_MAC_TOKEN", None)
    if backend: env["AGENT_BACKEND"] = backend
    proc = subprocess.Popen([sys.executable, str(ROOT.parent / "worker" / "worker.py"), "--master", _worker_ws_url(), "--slot-id", slot_id, "--role", role, "--workspace", workspace, "--host-name", socket.gethostname()], shell=False, env=env)
    state.local_workers[slot_id] = proc
    return proc

def _stop_local_worker(slot_id: str) -> None:
    proc = state.local_workers.pop(slot_id, None)
    if proc is None or proc.poll() is not None: return
    proc.terminate()
    try: proc.wait(timeout=2)
    except subprocess.TimeoutExpired: proc.kill()

def _remote_ws_hint() -> str:
    host = _cached_tailscale_ip() or os.getenv("MAC_TAILSCALE_IP", "") or "<MAC_TAILSCALE_IP>"
    return f"ws://{host}:{int(os.getenv('PORT', '8000'))}/ws/worker"


async def require_token(request: Request) -> None:
    verify_token(token_from_request(request))


async def require_worker_token(request: Request) -> None:
    token = token_from_request(request)
    if HUB_TOKEN and token and state.db.device_by_token(token_digest(token)):
        return
    verify_token(token)


@asynccontextmanager
async def lifespan(_: FastAPI):
    state.db.init()
    async def sweep_gui_state() -> None:
        while True:
            await asyncio.sleep(15)
            state._sweep_expired_gui_state()
    gui_sweeper = asyncio.create_task(sweep_gui_state())
    if not state.db.get_default_planner_slot() and not state.db.get_node_binding("mac-antigravity"):
        state.db.upsert_node_binding("mac-antigravity", role="planner", is_default_planner=True, spawn_local=False)
    if "pytest" not in sys.modules and os.getenv("AGENT_AUTO_SPAWN_BINDINGS", "1") == "1":
        for binding in state.db.list_node_bindings():
            if binding.get("spawn_local") and binding["slot_id"] not in BUILTIN_LOCAL_SLOTS and binding["slot_id"] not in state.local_workers:
                _spawn_local_worker(binding["slot_id"], binding["role"], binding["backend"], binding["workspace"])
    yield
    gui_sweeper.cancel()
    try:
        await gui_sweeper
    except asyncio.CancelledError:
        pass
    for sid in list(state.local_workers):
        _stop_local_worker(sid)
    for slot in list(state.slots.values()):
        if slot.get("ws"):
            try:
                await slot["ws"].close()
            except Exception:
                pass
    await state.pool.close()


app = FastAPI(title="Multi-Agent Workbench Master", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/health", dependencies=[Depends(require_token)])
@app.get("/api/health", dependencies=[Depends(require_token)])
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "master", "slots": len(state.slots)}


@app.get("/api/state", dependencies=[Depends(require_token)])
async def api_state() -> dict[str, Any]:
    return state.snapshot()

@app.get("/api/bindings", dependencies=[Depends(require_token)])
async def list_bindings() -> dict[str, Any]:
    return {"bindings": state.db.list_node_bindings(), "default_planner": state.db.get_default_planner_slot()}

@app.post("/api/bindings", dependencies=[Depends(require_token)])
async def create_binding(payload: dict[str, Any]) -> dict[str, Any]:
    sid, role = str(payload.get("slot_id", "")).strip(), str(payload.get("role", "")).strip()
    backend, mode = str(payload.get("backend", "")).strip(), str(payload.get("mode", "remote"))
    if not _SLOT_ID_RE.fullmatch(sid): raise HTTPException(400, "无效节点 ID")
    if role not in {"planner", "coder", "reviewer"} or (backend and not _BACKEND_RE.fullmatch(backend)): raise HTTPException(400, "角色或后端无效")
    if mode not in {"local", "remote"}: raise HTTPException(400, "模式无效")
    if payload.get("set_default_planner") and role == "coder": raise HTTPException(400, "coder 不能作为默认 Planner")
    if state.db.get_node_binding(sid) or sid in state.slots: raise HTTPException(409, "节点 ID 已存在")
    workspace = _resolve_binding_workspace(str(payload.get("subdir", "")))
    binding = state.db.upsert_node_binding(sid, role=role, backend=backend, display_name=str(payload.get("display_name", "")), workspace=workspace, is_default_planner=bool(payload.get("set_default_planner")), spawn_local=mode == "local")
    if mode == "local":
        try: _spawn_local_worker(sid, role, backend, workspace)
        except OSError as exc:
            state.db.delete_node_binding(sid); raise HTTPException(502, "启动本机节点失败") from exc
    state.db.audit("binding_created", sid, json.dumps({"role": role, "backend": backend, "mode": mode}, ensure_ascii=False))
    await state.broadcast({"type": "bindings_updated", "default_planner": state.db.get_default_planner_slot()})
    command = f"HUB_TOKEN=<HUB_TOKEN> python worker/worker.py --master {_remote_ws_hint()} --slot-id {sid} --role {role} --workspace <WORKSPACE_PATH>"
    return {"ok": True, "binding": binding, "spawned": mode == "local", "remote_command": command if mode == "remote" else ""}

@app.patch("/api/bindings/{slot_id}", dependencies=[Depends(require_token)])
async def patch_binding(slot_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    old = state.db.get_node_binding(slot_id)
    if not old: raise HTTPException(404, "binding not found")
    prev_default = state.db.get_default_planner_slot()
    role = payload.get("role", old["role"]); backend = payload.get("backend", old["backend"])
    if role not in {"planner", "coder", "reviewer"} or (backend and not _BACKEND_RE.fullmatch(backend)): raise HTTPException(400, "角色或后端无效")
    if payload.get("is_default_planner") and role == "coder": raise HTTPException(400, "coder 不能作为默认 Planner")
    b = state.db.upsert_node_binding(slot_id, role=role, backend=backend, device_id=old["device_id"], display_name=payload.get("display_name", old["display_name"]), workspace=old["workspace"], is_default_planner=payload.get("is_default_planner"), spawn_local=bool(old["spawn_local"]))
    if slot_id in state.slots:
        slot = state.slots[slot_id]; slot["role"] = role; slot["manual_backend"] = bool(backend)
        if backend == "":
            slot["manual_backend"] = False
            _set_backend(slot, _recommended_backend(effective_backends(slot), slot_id) or slot.get("default_backend", ""))
        else: _set_backend(slot, backend)
        await state.slot_update(slot)
    if payload.get("is_default_planner") and prev_default and prev_default != slot_id and prev_default in state.slots:
        await state.slot_update(state.slots[prev_default])
    state.db.audit("binding_updated", slot_id, json.dumps({"role": role, "backend": backend, "display_name": b["display_name"], "is_default_planner": bool(b["is_default_planner"])}, ensure_ascii=False))
    await state.broadcast({"type": "bindings_updated", "default_planner": state.db.get_default_planner_slot()})
    return {"ok": True, "binding": b}

@app.delete("/api/bindings/{slot_id}", dependencies=[Depends(require_token)])
async def delete_binding(slot_id: str) -> dict[str, Any]:
    if slot_id in BUILTIN_LOCAL_SLOTS: raise HTTPException(400, "内置节点不可删除，可修改角色或锁定后端")
    _stop_local_worker(slot_id)
    if not state.db.delete_node_binding(slot_id): raise HTTPException(404, "binding not found")
    slot = state.slots.get(slot_id)
    if slot and slot.get("ws"):
        try: await slot["ws"].close(code=1000, reason="binding deleted")
        except Exception: pass
    state.slots.pop(slot_id, None)
    state.db.audit("binding_deleted", slot_id, "")
    await state.broadcast({"type": "bindings_updated", "default_planner": state.db.get_default_planner_slot()})
    return {"ok": True, "deleted": slot_id}


@app.get("/api/status", dependencies=[Depends(require_token)])
async def api_status() -> dict[str, Any]:
    return state.snapshot()


@app.get("/api/pool", dependencies=[Depends(require_token)])
async def api_pool() -> dict[str, Any]:
    providers = state.pool.status()
    return {"keys": providers, "providers": providers}


def public_provider(provider: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return provider metadata without ever exposing its API key."""
    if not provider:
        return provider
    item = dict(provider)
    secret = str(item.pop("api_key", "") or "")
    item["masked_key"] = state.pool._mask(secret) if secret else ""
    item["has_api_key"] = bool(secret)
    item.pop("models_json", None)
    return item


def checked_credentials(payload: dict[str, Any], stored: dict[str, Any] | None) -> tuple[str, str]:
    current = stored or {}
    value = payload.get("base_url", current.get("base_url"))
    if not isinstance(value, str):
        raise HTTPException(400, "请填写 Base URL")
    base_url = value.strip().rstrip("/")
    try:
        url = httpx.URL(base_url)
    except httpx.InvalidURL as exc:
        raise HTTPException(400, "Base URL 格式无效") from exc
    if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
            or url.query or url.fragment or any(c.isspace() for c in base_url)):
        raise HTTPException(400, "请使用不含账号、查询和片段的 HTTP(S) 地址")

    key = payload.get("api_key") or ""
    if not isinstance(key, str):
        raise HTTPException(400, "API Key 格式无效")
    key = key.strip()
    if not key and stored:
        if KeyPool._normalise_base(stored["base_url"]) != KeyPool._normalise_base(base_url):
            raise HTTPException(400, "更换 Base URL 后请重新输入 API Key")
        key = stored["api_key"]
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise HTTPException(400, "请填写有效的 API Key")
    return base_url, key


def provider_fields(payload: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    base_url, key = checked_credentials(payload, stored)
    fields: dict[str, Any] = {"base_url": base_url, "api_key": key}
    if stored and (key != stored["api_key"] or
                   KeyPool._normalise_base(base_url) != KeyPool._normalise_base(stored["base_url"])):
        fields.update(models=[], default_model="")
    for name in ("name", "default_model", "role_scope"):
        if name in payload:
            if not isinstance(payload[name], str):
                raise HTTPException(400, f"{name} 必须是字符串")
            fields[name] = payload[name].strip()
    if fields.get("name", (stored or {}).get("name", "")) == "":
        raise HTTPException(400, "请填写供应商名称")
    if fields.get("role_scope", "all") not in {"all", "planner", "coder", "reviewer"}:
        raise HTTPException(400, "无效的角色范围")
    if "priority" in payload:
        priority = payload["priority"]
        if type(priority) is not int or not -(2**31) <= priority < 2**31:
            raise HTTPException(400, "优先级必须为整数")
        fields["priority"] = priority
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise HTTPException(400, "enabled 必须为布尔值")
        fields["enabled"] = payload["enabled"]
    if "models" in payload or "models_json" in payload:
        models = payload.get("models", payload.get("models_json"))
        if isinstance(models, str):
            try:
                models = json.loads(models)
            except ValueError as exc:
                raise HTTPException(400, "模型列表格式无效") from exc
        if not isinstance(models, list) or any(not isinstance(m, str) for m in models):
            raise HTTPException(400, "模型列表必须为字符串数组")
        fields["models"] = list(dict.fromkeys(m.strip() for m in models if m.strip()))
    return fields


def require_provider(provider_id: str) -> dict[str, Any]:
    item = state.db.get_provider(provider_id)
    if not item:
        raise HTTPException(404, "provider not found")
    return item


async def providers_updated() -> None:
    await state.broadcast({"type": "providers_updated", "providers": state.pool.status()})
    for slot in list(state.slots.values()):
        await state.slot_update(slot)


@app.get("/api/providers", dependencies=[Depends(require_token)])
async def list_providers() -> dict[str, Any]:
    return {"providers": [public_provider(item) for item in state.db.list_providers()]}


@app.get("/api/providers/{provider_id}", dependencies=[Depends(require_token)])
async def get_provider(provider_id: str) -> dict[str, Any]:
    return {"provider": public_provider(require_provider(provider_id))}


@app.post("/api/providers", dependencies=[Depends(require_token)])
async def create_provider(payload: dict[str, Any]) -> dict[str, Any]:
    provider_id = state.db.create_provider(provider_fields(payload))
    await providers_updated()
    return {"provider": public_provider(state.db.get_provider(provider_id))}


@app.put("/api/providers/{provider_id}", dependencies=[Depends(require_token)])
@app.patch("/api/providers/{provider_id}", dependencies=[Depends(require_token)])
async def update_provider(provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    fields = provider_fields(payload, require_provider(provider_id))
    provider = state.db.update_provider(provider_id, **fields)
    await providers_updated()
    return {"provider": public_provider(provider)}


@app.delete("/api/providers/{provider_id}", dependencies=[Depends(require_token)])
async def delete_provider(provider_id: str) -> dict[str, Any]:
    if not state.db.delete_provider(provider_id):
        raise HTTPException(404, "provider not found")
    await providers_updated()
    return {"ok": True, "id": provider_id}


@app.post("/api/providers/{provider_id}/toggle", dependencies=[Depends(require_token)])
async def toggle_provider(provider_id: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    current = require_provider(provider_id)
    enabled = (payload or {}).get("enabled", not current["enabled"])
    if not isinstance(enabled, bool):
        raise HTTPException(400, "enabled 必须为布尔值")
    provider = state.db.set_provider_enabled(provider_id, enabled)
    await providers_updated()
    return {"provider": public_provider(provider)}


@app.post("/api/providers/probe", dependencies=[Depends(require_token)])
async def probe_provider(payload: dict[str, Any]) -> dict[str, Any]:
    provider_id = payload.get("provider_id") or payload.get("id")
    stored = require_provider(str(provider_id)) if provider_id else None
    base_url, key = checked_credentials(payload, stored)
    # A draft must not overwrite the model catalogue of the saved provider.
    if (not stored or key != stored["api_key"] or
            KeyPool._normalise_base(base_url) != KeyPool._normalise_base(stored["base_url"])):
        return await state.pool.probe_provider(base_url, key)
    result = await state.pool.probe_saved(stored)
    await providers_updated()
    return {**result, "provider": public_provider(state.db.get_provider(stored["id"]))}


def _build_review_packet(pipeline: dict[str, Any], subtask: dict[str, Any]) -> str:
    """Build the Markdown handoff a human or external Reviewer can consume."""
    requirement = str(pipeline.get("requirement") or "")
    title = str(subtask.get("title") or "")
    description = str(subtask.get("description") or "")
    acceptance = str(subtask.get("acceptance") or "")
    test_output = str(subtask.get("test_output") or "")[:6000]
    diff = str(subtask.get("diff") or "")[:12000]
    return "\n".join((
        "# 待审查任务", "", "## 流水线需求", requirement, "",
        "## 子任务", f"### {title}", description, "",
        "## 预写审查清单", acceptance, "", "## 测试结果",
        "```text", test_output, "```", "", "## 代码 Diff",
        "```diff", diff, "```",
    ))


@app.get("/api/reviews/pending", dependencies=[Depends(require_token)])
async def api_pending_reviews() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for pipeline in state.orchestrator.list_pipelines(100):
        pipeline_id = str(pipeline.get("pipeline_id") or "")
        pipeline_status = str(pipeline.get("status") or "")
        subtasks = list(pipeline.get("subtasks") or [])
        if pipeline_id:
            persisted_subtasks = state.db.list_subtasks(pipeline_id)
            known_ids = {str(item.get("subtask_id") or item.get("id") or "") for item in subtasks if isinstance(item, dict)}
            subtasks.extend(
                item for item in persisted_subtasks
                if str(item.get("subtask_id") or item.get("id") or "") not in known_ids
            )
        for subtask in subtasks:
            if not isinstance(subtask, dict):
                continue
            subtask_status = str(subtask.get("status") or "")
            if not (subtask_status == "reviewing" or (
                pipeline_status == "waiting_review" and subtask_status in {"reviewing", "pending_review"}
            )):
                continue
            subtask_id = str(subtask.get("subtask_id") or subtask.get("id") or "")
            acceptance = str(subtask.get("acceptance") or "")
            diff = str(subtask.get("diff") or "")
            test_output = str(subtask.get("test_output") or "")
            item = {
                "id": f"{pipeline_id}:{subtask_id}",
                "pipeline_id": pipeline_id,
                "pipeline_status": pipeline_status,
                "requirement": str(pipeline.get("requirement") or ""),
                "subtask_id": subtask_id,
                "title": str(subtask.get("title") or ""),
                "description": str(subtask.get("description") or ""),
                "acceptance": acceptance,
                "coder_slot_id": subtask.get("coder_slot_id") or subtask.get("assigned_slot"),
                "diff": diff, "test_output": test_output,
                "attempt": subtask.get("attempt", subtask.get("round", 0)),
            }
            item["review_packet"] = _build_review_packet(
                pipeline, {**subtask, "acceptance": acceptance, "diff": diff, "test_output": test_output}
            )
            items.append(item)
    return {"count": len(items), "reviews": items}


@app.get("/api/pipelines", dependencies=[Depends(require_token)])
async def api_pipelines(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    return {"pipelines": state.orchestrator.list_pipelines(limit)}


@app.get("/api/pipelines/{pipeline_id}/messages", dependencies=[Depends(require_token)])
async def api_pipeline_messages(pipeline_id: str) -> dict[str, Any]:
    if not state.orchestrator.get_pipeline(pipeline_id):
        raise HTTPException(404, "pipeline not found")
    return {"messages": state.db.list_pipeline_messages(pipeline_id)}


@app.post("/api/pipelines/{pipeline_id}/messages", dependencies=[Depends(require_token)])
async def post_pipeline_message(pipeline_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not state.orchestrator.get_pipeline(pipeline_id):
        raise HTTPException(404, "pipeline not found")
    content = str(payload.get("content") or payload.get("message") or "").strip()
    if not content:
        raise HTTPException(400, "content is required")
    message = {
        "id": state.db.add_pipeline_message(
            pipeline_id,
            payload.get("subtask_id"),
            str(payload.get("sender_slot") or request.headers.get("X-Operator") or "operator"),
            str(payload.get("sender_role") or "user"),
            str(payload.get("target_slot") or ""),
            str(payload.get("kind") or "chat"),
            content,
        ),
        "pipeline_id": pipeline_id,
        "subtask_id": payload.get("subtask_id"),
        "sender_slot": str(payload.get("sender_slot") or request.headers.get("X-Operator") or "operator"),
        "sender_role": str(payload.get("sender_role") or "user"),
        "target_slot": str(payload.get("target_slot") or ""),
        "kind": str(payload.get("kind") or "chat"),
        "content": content,
        "created_at": time.time(),
    }
    await state.broadcast({"type": "pipeline_message", "message": message})
    return {"message": message}


def _chat_or_404(chat_id: str) -> dict[str, Any]:
    chat = state.db.get_master_chat(chat_id)
    if not chat:
        raise HTTPException(404, "chat not found")
    return chat


def _workspace_directory(raw: Any) -> Path:
    try:
        if isinstance(raw, str) and raw.strip():
            target = Path(raw).expanduser().resolve()
            if target.is_dir() and target != Path("/"):
                return target
    except (OSError, ValueError, RuntimeError):
        pass
    raise HTTPException(400, "请选择有效的本地文件夹（不能为根目录）")


@app.get("/api/workspaces", dependencies=[Depends(require_token)])
async def list_workspaces(request: Request) -> dict[str, Any]:
    rows = [{**w, "exists": Path(w["path"]).is_dir(), "is_git": (Path(w["path"]) / ".git").exists()} for w in state.db.list_local_workspaces()]
    state.db.audit("workspaces_listed", operator=plugin_operator(request))
    return {"workspaces": rows}


@app.post("/api/workspaces", dependencies=[Depends(require_token)])
async def add_workspace(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    target = _workspace_directory(payload.get("path"))
    row = state.db.add_local_workspace(str(target), str(payload.get("name") or ""))
    state.db.audit("workspace_added", detail=row["path"], operator=plugin_operator(request))
    return {"workspace": row}


@app.delete("/api/workspaces/{workspace_id}", dependencies=[Depends(require_token)])
async def delete_workspace(workspace_id: str, request: Request) -> dict[str, Any]:
    if not state.db.delete_local_workspace(workspace_id):
        raise HTTPException(404, "workspace not found")
    state.db.audit("workspace_deleted", detail=workspace_id, operator=plugin_operator(request))
    return {"ok": True, "id": workspace_id}


@app.post("/api/local/pick-folder", dependencies=[Depends(require_token)])
async def pick_local_folder(request: Request) -> dict[str, Any]:
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 本机弹出文件夹选择器")
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["osascript", "-e", 'POSIX path of (choose folder with prompt "选择要引入的工作区文件夹")'],
            capture_output=True, text=True, timeout=120, check=False, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(502, "本地文件夹选择器未能完成") from exc
    if result.returncode != 0:
        state.db.audit("workspace_picker_cancelled", operator=plugin_operator(request))
        return {"cancelled": True}
    target = _workspace_directory(result.stdout.strip())
    row = state.db.add_local_workspace(str(target))
    state.db.audit("workspace_added", detail=row["path"], operator=plugin_operator(request))
    return {"cancelled": False, "workspace": {**row, "exists": True, "is_git": (target / ".git").exists()}}


@app.get("/api/chats", dependencies=[Depends(require_token)])
async def list_master_chats() -> dict[str, Any]:
    return {"chats": state.db.list_master_chats()}


@app.post("/api/chats", dependencies=[Depends(require_token)])
async def create_master_chat(payload: dict[str, Any]) -> dict[str, Any]:
    brain = str(payload.get("brain") or "").strip().lower()
    if brain not in ALLOWED_CHAT_BRAINS:
        raise HTTPException(400, "brain must be one of codex, gemini, agy, antigravity")
    workspace_path = _validated_chat_workspace(payload.get("workspace_path", ""))
    permission_mode = _validated_permission_mode(payload.get("permission_mode"))
    return {"chat": state.db.create_master_chat(brain, payload.get("title"), workspace_path=workspace_path, permission_mode=permission_mode)}


@app.get("/api/chats/pending", dependencies=[Depends(require_token)])
async def list_pending_chats(brain: str = Query("")) -> dict[str, Any]:
    return {"chats": state.db.list_pending_master_chats(brain)}


@app.get("/api/chats/{chat_id}", dependencies=[Depends(require_token)])
async def get_master_chat(chat_id: str) -> dict[str, Any]:
    return {"chat": _chat_or_404(chat_id)}


@app.patch("/api/chats/{chat_id}", dependencies=[Depends(require_token)])
async def rename_master_chat(chat_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not {"title", "workspace_path", "permission_mode"}.intersection(payload):
        raise HTTPException(400, "title, workspace_path or permission_mode is required")
    title = str(payload.get("title") or "").strip()
    if "title" in payload and not title:
        raise HTTPException(400, "title is required")
    workspace_path = _validated_chat_workspace(payload["workspace_path"]) if "workspace_path" in payload else None
    permission_mode = _validated_permission_mode(payload["permission_mode"]) if "permission_mode" in payload else None
    chat = _chat_or_404(chat_id)
    if "title" in payload:
        chat = state.db.rename_master_chat(chat_id, title)
    if workspace_path is not None:
        chat = state.db.update_master_chat_workspace(chat_id, workspace_path)
    if permission_mode is not None:
        chat = state.db.update_master_chat_permission_mode(chat_id, permission_mode)
    event = "master_chat_updated" if {"workspace_path", "permission_mode"}.intersection(payload) else "master_chat_renamed"
    state.db.audit(event, task_id=chat_id, detail=json.dumps(payload, ensure_ascii=False), operator=request.headers.get("X-Operator", "operator"))
    return {"chat": chat}


@app.delete("/api/chats/{chat_id}", dependencies=[Depends(require_token)])
async def delete_master_chat(chat_id: str, request: Request) -> dict[str, Any]:
    if not state.db.delete_master_chat(chat_id):
        raise HTTPException(404, "chat not found")
    state.db.audit("master_chat_deleted", task_id=chat_id, operator=request.headers.get("X-Operator", "operator"))
    return {"ok": True, "chat_id": chat_id}


async def _push_chat_message(chat_id: str, role: str, content: str, brain: str) -> dict[str, Any]:
    msg = state.db.add_master_chat_message(chat_id, role, content, brain)
    chat = state.db.get_master_chat(chat_id, include_messages=False)
    await state.broadcast({"type": "master_chat_message", "message": msg, "chat": chat})
    return msg


async def _auto_reply_master_chat(chat_id: str, brain: str, prompt: str, cwd: str | None = None, permission_mode: str = "review") -> None:
    reply_text = ""
    role = "assistant"
    try:
        if brain == "codex":
            config = _mcp_servers_config().get("codex-pc")
            if config and _mcp_transport(config) == "http":
                try:
                    async def _call_codex_mcp() -> str:
                        _, session = await _mcp_http_request(
                            config, "initialize",
                            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "multi-agent-workbench", "version": "1.0.0"}},
                        )
                        await _mcp_http_request(config, "notifications/initialized", {}, session)
                        result, _ = await _mcp_http_request(config, "tools/call", {"name": "ask_codex", "arguments": {"question": prompt}}, session)
                        content_items = ((result or {}).get("result") or {}).get("content") or []
                        text = "\n".join(str(x.get("text", "")) for x in content_items if isinstance(x, dict)).strip()
                        return str(_mcp_redact(text, _mcp_secrets(config)))

                    reply_text = await asyncio.wait_for(_call_codex_mcp(), timeout=15.0)
                except Exception:
                    reply_text = ""
            if not reply_text:
                import shutil
                codex_bin = shutil.which("codex")
                if not codex_bin:
                    raise RuntimeError("未检测到本机 codex CLI，且 codex-pc MCP 暂不可用")
                cli_account = state.db.get_active_cli_account("codex")
                allowed, lock_reason = _check_cli_account_lock("codex", cli_account)
                if not allowed:
                    raise RuntimeError(lock_reason)
                cli_args = _build_cli_args(codex_bin, brain, prompt, permission_mode)
                lock_id = _acquire_cli_lock(cli_account, "codex", chat_id)
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cli_args,
                        cwd=cwd,
                        env=_cli_profile_env(cli_account),
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    out, err = await asyncio.wait_for(proc.communicate(), timeout=180)
                    reply_text = (out.decode("utf-8", errors="replace") or err.decode("utf-8", errors="replace")).strip()
                    if not reply_text:
                        reply_text = f"codex exec 已完成（exit={proc.returncode}）"
                    if cli_account:
                        state.db.record_cli_account_usage(cli_account["id"], proc.returncode == 0,
                                                          "" if proc.returncode == 0 else reply_text)
                except Exception as run_exc:
                    if cli_account:
                        state.db.record_cli_account_usage(cli_account["id"], False, str(run_exc))
                    raise
                finally:
                    _release_cli_lock(lock_id)
        elif brain == "agy":
            from worker.agent_runner import _find_cli

            agy_bin = _find_cli("agy")
            if not agy_bin:
                raise RuntimeError("未检测到本机 agy CLI")
            cli_account = state.db.get_active_cli_account("agy")
            allowed, lock_reason = _check_cli_account_lock("agy", cli_account)
            if not allowed:
                raise RuntimeError(lock_reason)
            cli_args = _build_cli_args(agy_bin, brain, prompt, permission_mode)
            lock_id = _acquire_cli_lock(cli_account, "agy", chat_id)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cli_args,
                    cwd=cwd,
                    env=_cli_profile_env(cli_account),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                out, err = await asyncio.wait_for(proc.communicate(), timeout=180)
                reply_text = (out.decode("utf-8", errors="replace").strip()
                              or err.decode("utf-8", errors="replace").strip()
                              or f"agy 已完成（exit={proc.returncode}）")
                if cli_account:
                    state.db.record_cli_account_usage(cli_account["id"], proc.returncode == 0,
                                                      "" if proc.returncode == 0 else reply_text)
            except Exception as run_exc:
                if cli_account:
                    state.db.record_cli_account_usage(cli_account["id"], False, str(run_exc))
                raise
            finally:
                _release_cli_lock(lock_id)
        elif brain == "gemini":
            import shutil
            gemini_bin = shutil.which("gemini")
            if not gemini_bin:
                raise RuntimeError("未检测到本机 gemini CLI")
            cli_account = state.db.get_active_cli_account("gemini")
            allowed, lock_reason = _check_cli_account_lock("gemini", cli_account)
            if not allowed:
                raise RuntimeError(lock_reason)
            cli_args = _build_cli_args(gemini_bin, brain, prompt, permission_mode)
            lock_id = _acquire_cli_lock(cli_account, "gemini", chat_id)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cli_args,
                    cwd=cwd,
                    env=_cli_profile_env(cli_account),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                out, err = await asyncio.wait_for(proc.communicate(), timeout=180)
                reply_text = (out.decode("utf-8", errors="replace") or err.decode("utf-8", errors="replace")).strip()
                if cli_account:
                    state.db.record_cli_account_usage(cli_account["id"], proc.returncode == 0,
                                                      "" if proc.returncode == 0 else reply_text)
            except Exception as run_exc:
                if cli_account:
                    state.db.record_cli_account_usage(cli_account["id"], False, str(run_exc))
                raise
            finally:
                _release_cli_lock(lock_id)
    except Exception as exc:
        role = "system"
        reply_text = f"自动回复失败：{exc}"
    if reply_text:
        await _push_chat_message(chat_id, role, reply_text[:12000], brain)


async def _invoke_auto_reply_master_chat(chat_id: str, brain: str, prompt: str, cwd: str | None, permission_mode: str) -> None:
    """Invoke the reply hook while tolerating legacy test/integration callables."""
    try:
        await _auto_reply_master_chat(chat_id, brain, prompt, cwd=cwd, permission_mode=permission_mode)
    except TypeError as exc:
        if "permission_mode" not in str(exc):
            raise
        await _auto_reply_master_chat(chat_id, brain, prompt, cwd=cwd)


@app.post("/api/chats/{chat_id}/messages", dependencies=[Depends(require_token)])
async def post_master_chat_message(chat_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    chat = _chat_or_404(chat_id)
    content = str(payload.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "content is required")
    permission_mode = _validated_permission_mode(payload.get("permission_mode") if "permission_mode" in payload else chat.get("permission_mode"))
    role = str(payload.get("role") or "user").strip() or "user"
    message = await _push_chat_message(chat_id, role, content, chat["brain"])
    external = payload.get("external_session_id")
    if external is not None:
        state.db.update_master_chat_session(chat_id, str(external))
    state.db.audit("master_chat_message", task_id=chat_id,
                   detail=json.dumps({"role": role, "brain": chat["brain"]}, ensure_ascii=False),
                   operator=request.headers.get("X-Operator", "operator"))
    response: dict[str, Any] = {"message": message, "chat": state.db.get_master_chat(chat_id, include_messages=False)}
    if role == "user" and chat["brain"] == "antigravity":
        await state.broadcast({"type": "master_chat_pending", "chat_id": chat_id, "brain": "antigravity", "message": message})
        if _online_gui_bridges("antigravity"):
            try:
                dispatched, duplicate = await _create_gui_job({
                    "target": {"app_profile": "antigravity"},
                    "prompt": content,
                    "permission_mode": "review",
                    "requires_user_approval": True,
                    "timeout_seconds": int(payload.get("timeout_seconds") or 300),
                    "idempotency_key": payload.get("idempotency_key") or f"chat:{chat_id}:{message.get('id')}",
                    "external_session_id": str(payload.get("external_session_id") or chat.get("external_session_id") or ""),
                    "account_id": payload.get("account_id"),
                    "account_group_id": payload.get("account_group_id"),
                    "chat_id": chat_id,
                }, chat_id=chat_id)
                response["status"] = "gui_bridge_dispatched"
                response["job_id"] = (dispatched.get("job") or {}).get("job_id")
                response["duplicate"] = duplicate
            except HTTPException as exc:
                if exc.status_code in {400, 409, 503}:
                    response["status"] = "waiting_bridge"
                    response["reply"] = str(exc.detail)
                else:
                    raise
        else:
            response["status"] = "waiting_bridge"
            response["reply"] = "当前没有在线且支持 antigravity 的 GUI Bridge，请先启动 Bridge。"
    elif role == "user" and payload.get("auto_reply", True) and chat["brain"] in {"codex", "gemini", "agy"}:
        chat_cwd = _resolve_chat_cwd(payload.get("subdir") or chat.get("workspace_path") or None)
        asyncio.create_task(_invoke_auto_reply_master_chat(chat_id, chat["brain"], content, chat_cwd, permission_mode))
        response["status"] = "auto_replying"
    return response


@app.post("/api/chats/{chat_id}/dispatch", dependencies=[Depends(require_token)])
async def dispatch_master_chat(chat_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    chat = _chat_or_404(chat_id)
    repo_path = str(payload.get("repo_path") or "").strip()
    if not repo_path:
        raise HTTPException(400, "repo_path is required")
    messages = chat.get("messages") or []
    context = "\n\n".join(f"{m['role']}: {m['content']}" for m in messages)
    requirement = str(payload.get("requirement") or context or chat.get("title") or "").strip()
    if not requirement:
        raise HTTPException(400, "requirement is required")
    target_slot = str(payload.get("target_slot") or payload.get("coder_slot_id") or "").strip()
    target_slots = [target_slot] if target_slot else []
    try:
        result = await state.orchestrator.start_pipeline(
            requirement, repo_path, str(payload.get("test_command") or "pytest"),
            target_slots=target_slots,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    pipeline_id = result.get("pipeline_id", "")
    system_message = state.db.add_master_chat_message(
        chat_id, "system", f"已派发流水线 {pipeline_id} 到 {target_slot or '在线 Coder 槽位'}", chat["brain"])
    state.db.audit("master_chat_dispatch", task_id=pipeline_id,
                   detail=json.dumps({"chat_id": chat_id, "repo_path": repo_path, "target_slot": target_slot}, ensure_ascii=False),
                   operator=request.headers.get("X-Operator", "operator"))
    return {"pipeline": result, "pipeline_id": pipeline_id, "message": system_message,
            "chat": state.db.get_master_chat(chat_id)}




@app.get("/api/pipelines/{pipeline_id}", dependencies=[Depends(require_token)])
async def api_pipeline(pipeline_id: str) -> dict[str, Any]:
    pipeline = state.orchestrator.get_pipeline(pipeline_id)
    if not pipeline:
        raise HTTPException(404, "pipeline not found")
    pipeline["reviews"] = state.db.list_reviews(pipeline_id)
    pipeline["logs"] = state.db.list_pipeline_logs(pipeline_id)
    return pipeline
@app.post("/api/pipelines", dependencies=[Depends(require_token)])
async def create_pipeline(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        requested_backend = str(payload.get("agent_backend", "") or "").strip()
        agent_mode = str(payload.get("agent_mode", "") or "").strip()
        agent_cli = str(payload.get("agent_cli", "") or "").strip()
        if requested_backend:
            if requested_backend.startswith("cli:"):
                agent_mode, agent_cli = "cli", requested_backend.split(":", 1)[1]
            else:
                agent_mode, agent_cli = requested_backend, ""
        allowed_backends = set(all_backend_catalog())
        requested_candidate = f"cli:{agent_cli}" if agent_mode.lower() == "cli" and agent_cli else agent_mode
        if (requested_candidate and requested_candidate.lower() not in {"api", "internal", "cli"}
                and requested_candidate.lower() not in allowed_backends):
            raise HTTPException(400, "invalid agent backend")
        result = await state.orchestrator.start_pipeline(
            payload.get("requirement") or payload.get("description", ""),
            payload.get("repo_path", ""),
            payload.get("test_command", "pytest"),
            payload.get("max_rounds", 3),
            payload.get("model", ""),
            agent_mode,
            agent_cli,
            payload.get("target_slots") or [],
            bool(payload.get("require_approval", False)),
            str(payload.get("planner_mode", "")),
            str(payload.get("reviewer_mode", "")),
        )
        state.db.audit("pipeline_created", task_id=result.get("pipeline_id"), detail=json.dumps(payload, ensure_ascii=False), operator=request.headers.get("X-Operator", "operator"))
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/pipelines/{pipeline_id}/plan", dependencies=[Depends(require_token)])
async def submit_pipeline_plan(pipeline_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        result = await state.orchestrator.submit_plan(pipeline_id, payload.get("subtasks") or [], str(payload.get("planner_slot") or "mac-antigravity"))
        state.db.audit("pipeline_plan_submitted", task_id=pipeline_id, detail=json.dumps(payload, ensure_ascii=False), operator=request.headers.get("X-Operator", "operator"))
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/pipelines/{pipeline_id}/subtasks/{subtask_id}/review", dependencies=[Depends(require_token)])
async def submit_pipeline_review(pipeline_id: str, subtask_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        result = await state.orchestrator.submit_review(pipeline_id, subtask_id, payload.get("decision", ""), payload.get("feedback", ""), str(payload.get("reviewer_slot") or "mac-antigravity"))
        state.db.audit("pipeline_review_submitted", task_id=subtask_id, detail=json.dumps(payload, ensure_ascii=False), operator=request.headers.get("X-Operator", "operator"))
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/worktrees", dependencies=[Depends(require_token)])
async def list_worktrees_api(pipeline_id: str | None = None, status: str | None = None):
    return {"worktrees": state.db.list_worktrees(pipeline_id=pipeline_id, status=status)}


@app.post("/api/worktrees/{worktree_id}/merge", dependencies=[Depends(require_token)])
async def merge_worktree_api(worktree_id: str, request: Request):
    item = state.db.get_worktree(worktree_id)
    if not item:
        raise HTTPException(404, "worktree not found")
    repo, branch = Path(item["repo_path"]).resolve(), str(item["branch"])
    if not (repo / ".git").exists() or not branch:
        raise HTTPException(400, "invalid worktree repository")
    from worker.agent_runner import list_worktrees as runner_list_worktrees
    registered = next((w for w in runner_list_worktrees(repo) if Path(w.get("path", "")).resolve() == Path(item["worktree_path"]).resolve()), None)
    if not registered or registered.get("branch") != branch:
        raise HTTPException(409, "worktree branch/path is not registered")
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True)
    if status.returncode != 0 or status.stdout.strip():
        raise HTTPException(409, "main repository has uncommitted changes")
    result = subprocess.run(["git", "-C", str(repo), "merge", "--no-commit", "--no-ff", branch], capture_output=True, text=True)
    if result.returncode != 0:
        files = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True).stdout.splitlines()
        subprocess.run(["git", "-C", str(repo), "merge", "--abort"], capture_output=True, text=True)
        state.db.update_worktree(worktree_id, status="conflict")
        raise HTTPException(409, {"message": "merge conflict", "files": files})
    committed = subprocess.run(["git", "-C", str(repo), "commit", "-m", f"Merge worktree {branch}"], capture_output=True, text=True)
    if committed.returncode != 0:
        subprocess.run(["git", "-C", str(repo), "merge", "--abort"], capture_output=True, text=True)
        raise HTTPException(409, "merge commit failed")
    state.db.update_worktree(worktree_id, status="merged")
    state.db.audit("worktree_merge", task_id=worktree_id, detail=json.dumps({"branch": branch}), operator=request.headers.get("X-Operator", "operator"))
    return {"worktree": state.db.get_worktree(worktree_id)}


@app.post("/api/worktrees/{worktree_id}/cleanup", dependencies=[Depends(require_token)])
async def cleanup_worktree_api(worktree_id: str, request: Request, payload: dict[str, Any] | None = None):
    item = state.db.get_worktree(worktree_id)
    if not item:
        raise HTTPException(404, "worktree not found")
    force = bool((payload or {}).get("force", False))
    from worker.agent_runner import remove_worktree
    try:
        result = remove_worktree(item["repo_path"], Path(item["worktree_path"]).name, force=force)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    state.db.update_worktree(worktree_id, status="removed")
    state.db.audit("worktree_cleanup", task_id=worktree_id, detail=json.dumps({"force": force, "result": result}), operator=request.headers.get("X-Operator", "operator"))
    return {"worktree": state.db.get_worktree(worktree_id), "result": result}


@app.get("/api/pipelines/{pipeline_id}/subtasks/{subtask_id}/annotations", dependencies=[Depends(require_token)])
async def list_annotations_api(pipeline_id: str, subtask_id: str):
    return {"annotations": state.db.list_annotations(pipeline_id, subtask_id)}


@app.post("/api/pipelines/{pipeline_id}/subtasks/{subtask_id}/annotations", dependencies=[Depends(require_token)])
async def create_annotation_api(pipeline_id: str, subtask_id: str, payload: dict[str, Any], request: Request):
    if not str(payload.get("file_path", "")).strip() or int(payload.get("line_number", 0)) < 1 or not str(payload.get("comment", "")).strip():
        raise HTTPException(400, "file_path, positive line_number and comment are required")
    return {"annotation": state.db.create_annotation(pipeline_id, subtask_id, payload["file_path"], payload["line_number"], payload["comment"], request.headers.get("X-Operator", "operator"))}


@app.post("/api/annotations/{annotation_id}/resolve", dependencies=[Depends(require_token)])
async def resolve_annotation_api(annotation_id: str):
    item = state.db.resolve_annotation(annotation_id)
    if not item:
        raise HTTPException(404, "annotation not found")
    return {"annotation": item}


def require_device(device_id: str):
    rows = state.db.list_devices(device_id=device_id)
    if not rows:
        raise HTTPException(404, "device not found")
    return rows[0]


@app.get("/api/devices", dependencies=[Depends(require_token)])
async def devices():
    return {"devices": state.db.list_devices()}


@app.get("/api/devices/{device_id}", dependencies=[Depends(require_token)])
async def device_detail(device_id: str):
    return {"device": require_device(device_id)}


@app.post("/api/devices/{device_id}/token", dependencies=[Depends(require_token)])
async def issue_device_token(device_id: str, payload: dict[str, str] | None = None):
    async with state.lock:
        slot_id = (payload or {}).get("slot_id", "").strip()
        token = secrets.token_urlsafe(32)
        if slot_id and not state.db.list_devices(device_id=device_id):
            if device_id.strip() != device_id or not device_id or device_id in {".", ".."}:
                raise HTTPException(400, "invalid device ID")
            if state.db.list_devices(slot_id=slot_id):
                raise HTTPException(409, "slot already bound")
            state.db.provision_device(device_id, slot_id, token_digest(token))
            state.db.audit("device_provisioned", device_id, slot_id)
        else:
            device = require_device(device_id)
            if slot_id and device["slot_id"] != slot_id:
                raise HTTPException(409, "slot mismatch")
            slot_id = device["slot_id"]
            if device["status"] != "active":
                raise HTTPException(409, "approve device first")
            state.db.change_device(device_id, "active", token_digest(token))
            if device["has_token"]:
                await close_device_session(device)
        state.db.audit("device_token_issued", device_id, slot_id)
    return JSONResponse({"device_id": device_id, "token": token}, headers={"Cache-Control": "no-store"})


async def close_device_session(device):
    slot_id = device["slot_id"]
    slot = state.slots.get(slot_id)
    if slot and slot.get("ws"):
        ws = slot["ws"]
        await state.disconnect_worker(ws, slot_id)
        try:
            await ws.close(code=4403, reason="device access changed")
        except (RuntimeError, WebSocketDisconnect):
            pass


async def change_device_status(device_id, status):
    async with state.lock:
        device = require_device(device_id)
        state.db.change_device(device_id, status)
        state.db.audit("device_" + status, device_id, device["slot_id"])
        if status != "active":
            for sid, item in list(state.command_approvals.items()):
                if item["device_id"] == device_id:
                    state.command_approvals.pop(sid)
                    state.db.audit("approval_cancelled", device_id, device["slot_id"], sid, item["risk"])
                    await state.broadcast({"type": "approval_resolved", "approval": {**item, "status": "cancelled"}})
            await close_device_session(device)
        return {"device": require_device(device_id)}


@app.post("/api/devices/{device_id}/approve", dependencies=[Depends(require_token)])
async def approve_device(device_id: str):
    return await change_device_status(device_id, "active")


@app.post("/api/devices/{device_id}/disable", dependencies=[Depends(require_token)])
async def disable_device(device_id: str):
    return await change_device_status(device_id, "disabled")


@app.post("/api/devices/{device_id}/revoke", dependencies=[Depends(require_token)])
async def revoke_device(device_id: str):
    return await change_device_status(device_id, "revoked")


@app.post("/api/devices/{device_id}/restart-worker", dependencies=[Depends(require_token)])
async def restart_worker(device_id: str):
    async with state.lock:
        device = require_device(device_id)
        if device["status"] != "active":
            raise HTTPException(409, "device is not active")
        slot_id = device["slot_id"]
        slot = state.idle_slot(slot_id)
        state.db.audit("restart_worker", device_id, slot_id)
        await slot["ws"].send_json({"type": "restart_worker"})
    return {"device_id": device_id, "slot_id": slot_id, "status": "restart_requested"}


def plugin_device(slot_id: str, active=False):
    devices = state.db.list_devices(slot_id=slot_id)
    if not devices:
        raise HTTPException(404, "slot not found")
    if active and devices[0]["status"] != "active":
        raise HTTPException(409, "device is not active")
    return devices[0]


def plugin_operator(request: Request):
    value = request.headers.get("X-Operator", "")
    if request.headers.get("X-Operator-Encoding") == "percent":
        value = unquote(value)
    return value.strip() or "operator"


@app.get("/api/slots/{slot_id}/plugins", dependencies=[Depends(require_token)])
async def list_plugins(slot_id: str, request: Request):
    plugin_device(slot_id)
    return {"plugins": state.db.list_plugins(slot_id, plugin_operator(request))}


@app.get("/api/slots/{slot_id}/health", dependencies=[Depends(require_token)])
async def slot_health(slot_id: str) -> dict[str, Any]:
    slot = state.slots.get(slot_id)
    if not slot:
        raise HTTPException(404, "slot not found")
    plugins = state.db.list_plugins(slot_id)
    return {"device_id": slot.get("device_id", ""), "slot_id": slot_id, "status": slot.get("status", "offline"), "worker_version": slot.get("worker_version", ""), "last_seen": slot.get("last_seen"), "capabilities": slot.get("capabilities") or [], "active_task_id": slot.get("current_task_id"), "plugin_count": len(plugins), "pending_plugin_approvals": sum(1 for plugin in plugins if plugin.get("status") == "pending_approval")}


@app.get("/api/slots/{slot_id}/logs", dependencies=[Depends(require_token)])
async def slot_logs(slot_id: str, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    slot = state.slots.get(slot_id)
    if not slot:
        raise HTTPException(404, "slot not found")
    return {"slot_id": slot_id, "logs": list(slot.get("logs") or [])[-limit:]}


@app.post("/api/slots/{slot_id}/plugins/install", dependencies=[Depends(require_token)])
async def install_plugin(slot_id: str, request: Request, payload: dict):
    manifest = payload.get("manifest", payload)
    auto_enable = payload.get("auto_enable", False)
    if not isinstance(manifest, dict) or not isinstance(auto_enable, bool):
        raise HTTPException(400, "invalid manifest or auto_enable")
    manifest = manifest.copy()
    manifest.pop("auto_enable", None)
    for key in ("id", "name", "version"):
        value = manifest.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise HTTPException(400, f"invalid {key}")
        manifest[key] = value.strip()
    if not PLUGIN_ID_RE.fullmatch(manifest["id"]):
        raise HTTPException(400, "invalid plugin id")
    permissions = manifest.get("permissions")
    if not isinstance(permissions, list) or any(
        not isinstance(p, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,119}", p) for p in permissions
    ):
        raise HTTPException(400, "invalid permissions")
    async with state.lock:
        device = plugin_device(slot_id, active=True)
        return {"plugin": state.db.upsert_plugin(slot_id, device["device_id"], manifest,
                                                 plugin_operator(request), auto_enable)}


@app.post("/api/slots/{slot_id}/plugins/{plugin_id}/enable", dependencies=[Depends(require_token)])
async def enable_plugin(slot_id: str, plugin_id: str, request: Request):
    async with state.lock:
        plugin_device(slot_id, active=True)
        current = state.db.get_plugin(slot_id, plugin_id)
        if not current:
            raise HTTPException(404, "plugin not found")
        expected = request.headers.get("If-Match")
        if expected and expected != f'"{current["updated_at"]}"':
            raise HTTPException(412, "插件已更新，请刷新后重新审核权限")
        return {"plugin": state.db.update_plugin_status(slot_id, plugin_id, "enabled", plugin_operator(request))}


@app.post("/api/slots/{slot_id}/plugins/{plugin_id}/disable", dependencies=[Depends(require_token)])
async def disable_plugin(slot_id: str, plugin_id: str, request: Request):
    async with state.lock:
        plugin = state.db.update_plugin_status(slot_id, plugin_id, "disabled", plugin_operator(request))
        if not plugin:
            raise HTTPException(404, "plugin not found")
        return {"plugin": plugin}


@app.post("/api/slots/{slot_id}/plugins/{plugin_id}/rollback", dependencies=[Depends(require_token)])
async def rollback_plugin(slot_id: str, plugin_id: str, request: Request):
    async with state.lock:
        try:
            plugin = state.db.rollback_plugin(slot_id, plugin_id, plugin_operator(request))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not plugin:
            raise HTTPException(404, "plugin not found")
        return {"plugin": plugin}


@app.get("/api/audit", dependencies=[Depends(require_token)])
async def audit_logs(device_id: str | None = None, slot_id: str | None = None,
                     task_id: str | None = None, limit: int = Query(100, ge=1, le=1000)):
    return {"logs": state.db.list_audit(device_id, slot_id, task_id, limit)}


@app.get("/api/mcp/servers", dependencies=[Depends(require_token)])
async def mcp_servers() -> list[dict[str, Any]]:
    return _mcp_public_servers()


def _mcp_config_or_404(name: str) -> dict[str, Any]:
    config = _mcp_servers_config().get(name)
    if not config:
        raise HTTPException(404, "MCP server not found")
    return config


LOCAL_APPS = {"antigravity": "Antigravity", "codex": "Codex", "gemini": "Gemini", "rustdesk": "RustDesk"}


def _protocol_skill_source_path() -> Path:
    return ROOT.parent.joinpath(".agents", "skills", "multi-agent-planner-protocol", "SKILL.md")


def _protocol_skill_target_map() -> dict[str, Path]:
    return {
        "antigravity": Path.home().joinpath(".gemini", "config", "skills", "multi-agent-planner-protocol", "SKILL.md"),
        "codex": Path.home().joinpath(".codex", "skills", "multi-agent-planner-protocol", "SKILL.md"),
    }


def _protocol_target_names(targets: Any) -> list[str]:
    if targets is None or targets == "all" or (isinstance(targets, list) and "all" in targets):
        return list(_protocol_skill_target_map())
    if isinstance(targets, str):
        names = [targets]
    elif isinstance(targets, list):
        names = targets
    else:
        raise HTTPException(400, "targets must be a list, string, or null")
    names = [str(name) for name in names]
    unknown = [name for name in names if name not in _protocol_skill_target_map()]
    if unknown:
        raise HTTPException(400, f"未知协议 Skill 目标: {', '.join(unknown)}")
    return names


def _protocol_path_has_symlink(path: Path) -> bool:
    current = path
    while True:
        if current.is_symlink():
            return True
        if current == current.parent:
            return False
        current = current.parent


def _protocol_skill_install_status(source: Path, target: Path) -> str:
    if _protocol_path_has_symlink(target):
        return "rejected_symlink"
    if not target.exists():
        return "missing"
    try:
        return "up_to_date" if target.read_bytes() == source.read_bytes() else "out_of_date"
    except OSError:
        return "unreadable"


def _install_protocol_skill(targets=None) -> dict[str, Any]:
    source = _protocol_skill_source_path()
    if not source.is_file():
        raise HTTPException(404, "协议 Skill 源文件不存在")
    names = _protocol_target_names(targets)
    content = source.read_bytes()
    results = []
    for name in names:
        target = _protocol_skill_target_map()[name]
        if _protocol_path_has_symlink(target):
            raise HTTPException(400, f"拒绝向符号链接目标或父目录写入: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() == content:
            status = "up_to_date"
        else:
            temp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            try:
                temp.write_bytes(content)
                os.replace(temp, target)
            finally:
                try:
                    temp.unlink()
                except FileNotFoundError:
                    pass
            status = "installed"
        results.append({"target": name, "path": str(target), "status": status})
    return {"name": "multi-agent-planner-protocol", "source_path": str(source), "results": results}


@app.get("/api/duo/protocol-skill", dependencies=[Depends(require_token)])
async def protocol_skill_status() -> dict[str, Any]:
    source = _protocol_skill_source_path()
    content = source.read_text(encoding="utf-8") if source.is_file() else ""
    target_map = _protocol_skill_target_map()
    targets = []
    for name, target in target_map.items():
        targets.append({"target": name, "path": str(target), "status": _protocol_skill_install_status(source, target) if source.is_file() else "source_missing"})
    return {"name": "multi-agent-planner-protocol", "source_path": str(source), "exists": source.is_file(), "content": content, "targets": targets}


@app.post("/api/duo/install-protocol-skill", dependencies=[Depends(require_token)])
async def install_protocol_skill(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    result = _install_protocol_skill(payload.get("targets"))
    state.db.audit("duo_install_protocol_skill", detail=json.dumps(result, ensure_ascii=False), operator=plugin_operator(request))
    return result
CLI_ACCOUNT_PLATFORMS = {"agy", "codex", "claude", "gemini", "codebuddy"}
DEFAULT_GUI_APPS = {"agy": "Antigravity", "codex": "Codex", "gemini": "Gemini"}
ALLOWED_ENDPOINT_KINDS = {"gui", "cli"}
ALLOWED_ACCOUNT_SOURCES = {"official", "relay"}


def _gui_app_installed(app_name: str) -> bool:
    if sys.platform != "darwin":
        return False
    name = str(app_name or "").strip()
    if not name:
        return False
    return (
        Path.home().joinpath("Applications", f"{name}.app").is_dir()
        or Path(chr(47), "Applications", f"{name}.app").is_dir()
    )


def _discover_local_agent_accounts() -> list[dict[str, Any]]:
    discovered: list[dict[str, Any]] = []
    installed_gui: dict[str, bool] = {
        platform: _gui_app_installed(app_name)
        for platform, app_name in DEFAULT_GUI_APPS.items()
    }
    for platform, app_name in DEFAULT_GUI_APPS.items():
        if installed_gui[platform]:
            discovered.append({
                "endpoint_kind": "gui",
                "account_source": "official",
                "platform": platform,
                "label": f"{app_name} 桌面端",
                "gui_app_name": app_name,
                "shares_gui_account": True,
            })

    cli_display_names = {
        "agy": "Antigravity",
        "codex": "Codex",
        "claude": "Claude",
        "gemini": "Gemini",
        "codebuddy": "CodeBuddy",
    }
    for platform, display_name in cli_display_names.items():
        if not shutil.which(platform):
            continue
        gui_app_name = DEFAULT_GUI_APPS.get(platform, "")
        gui_installed = bool(gui_app_name and installed_gui.get(platform, False))
        discovered.append({
            "endpoint_kind": "cli",
            "account_source": "official",
            "platform": platform,
            "label": f"{display_name} CLI 默认",
            "gui_app_name": gui_app_name if gui_installed else "",
            "shares_gui_account": gui_installed,
        })
    return discovered


def _cli_account_fields(payload: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name, allowed, default in (
        ("endpoint_kind", ALLOWED_ENDPOINT_KINDS, "cli"),
        ("account_source", ALLOWED_ACCOUNT_SOURCES, "official"),
    ):
        if name not in payload and partial:
            continue
        value = str(payload.get(name, default) or "").strip().lower()
        if value not in allowed:
            raise HTTPException(400, f"{name} must be one of {sorted(allowed)}")
        fields[name] = value
    if "relay_url" in payload or not partial:
        value = payload.get("relay_url", "")
        if not isinstance(value, str):
            raise HTTPException(400, "relay_url must be a valid string")
        value = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise HTTPException(400, "relay_url must be a valid string")
        fields["relay_url"] = value
    if "account_group_id" in payload or not partial:
        value = payload.get("account_group_id", "")
        if not isinstance(value, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise HTTPException(400, "account_group_id must be a valid string")
        fields["account_group_id"] = value.strip()
    return fields


def _effective_profile_home(profile_dir: str) -> Path:
    raw = str(profile_dir or "").strip()
    if not raw:
        return Path.home()
    return Path(raw).expanduser()


def _cli_profile_env(account: dict[str, Any] | None) -> dict[str, str] | None:
    if not account:
        return None
    raw_dir = str(account.get("profile_dir") or "").strip()
    if not raw_dir:
        return None
    home_path = Path(raw_dir).expanduser().resolve()
    home_path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["HOME"] = str(home_path)
    if account.get("platform") == "codex":
        codex_home = home_path / ".codex"
        codex_home.mkdir(parents=True, exist_ok=True)
        env["CODEX_HOME"] = str(codex_home)
    return env


def _cli_account_auth_ok(platform: str, profile_dir: str) -> bool:
    home = _effective_profile_home(profile_dir)
    plat = str(platform or "").strip().lower()
    if plat == "agy":
        root = home / ".gemini" / "antigravity-cli"
        return (root / "settings.json").is_file() or (root / "jetski_state.pbtxt").is_file()
    if plat == "codex":
        codex_root = home / ".codex"
        return bool(os.environ.get("OPENAI_API_KEY")) or (codex_root / "auth.json").is_file() or (codex_root / "config.toml").is_file()
    if plat == "claude":
        return bool(os.environ.get("ANTHROPIC_API_KEY")) or (home / ".claude").is_dir()
    if plat == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY")) or (home / ".gemini").is_dir()
    if plat == "codebuddy":
        return (home / ".codebuddy").is_dir()
    return False


def _is_gui_app_running(app_name: str) -> bool:
    name = str(app_name or "").strip()
    if not name or sys.platform != "darwin":
        return False
    try:
        if subprocess.run(["pgrep", "-x", name], shell=False, timeout=1, check=False,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return True
        return subprocess.run(["pgrep", "-f", f"/{name}.app/"], shell=False, timeout=1, check=False,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _check_cli_account_lock(platform: str, account: dict[str, Any] | None) -> tuple[bool, str]:
    if not account:
        return True, ""
    state._sweep_expired_gui_state()
    aid = str(account.get("id") or "")
    label = str(account.get("label") or aid)
    if aid and aid in state.active_cli_locks:
        return False, f"账号「{label}」正在执行 CLI 任务，为避免同账号并发风控，请等待完成或切换其他账号。"
    group = str(account.get("account_group_id") or "").strip()
    for lock in state.active_gui_locks.values():
        if float(lock.get("expires_at", 0) or 0) > time.time() and aid and str(lock.get("account_id") or "") == aid:
            return False, f"GUI 任务正在使用账号「{label}」，请等待完成或切换其他账号。"
    if group:
        for lock in state.active_gui_locks.values():
            if float(lock.get("expires_at", 0) or 0) > time.time() and str(lock.get("account_group_id") or "") == group:
                return False, f"GUI 任务正在使用该账号组（{group}），请等待完成或切换其他账号。"
    if account.get("shares_gui_account"):
        gui_app = str(account.get("gui_app_name") or DEFAULT_GUI_APPS.get(platform, "")).strip()
        if gui_app and _is_gui_app_running(gui_app):
            return False, f"检测到 {gui_app} 桌面端正在运行（与「{label}」同账号互斥保护），为避免封号已阻止启动 CLI。请先关闭 {gui_app} 或在设置中切换其他备用账号。"
    return True, ""


def _acquire_cli_lock(account: dict[str, Any] | None, platform: str, chat_id: str) -> str:
    if not account:
        return ""
    aid = str(account.get("id") or "")
    if not aid:
        return ""
    state.active_cli_locks[aid] = {
        "account_id": aid,
        "platform": platform,
        "label": str(account.get("label") or aid),
        "gui_app_name": str(account.get("gui_app_name") or DEFAULT_GUI_APPS.get(platform, "")),
        "shares_gui_account": bool(account.get("shares_gui_account")),
        "account_group_id": str(account.get("account_group_id") or ""),
        "chat_id": chat_id,
        "started_at": time.time(),
    }
    return aid


def _release_cli_lock(account_id: str) -> None:
    if account_id:
        state.active_cli_locks.pop(account_id, None)


def _enrich_cli_account(account: dict[str, Any]) -> dict[str, Any]:
    plat = str(account.get("platform") or "")
    gui_app = str(account.get("gui_app_name") or DEFAULT_GUI_APPS.get(plat, "")).strip()
    gui_running = bool(account.get("shares_gui_account") and gui_app and _is_gui_app_running(gui_app))
    cli_locked = account["id"] in state.active_cli_locks
    allowed, lock_reason = _check_cli_account_lock(plat, account)
    return {
        **account,
        "gui_app_name": gui_app,
        "auth_ok": _cli_account_auth_ok(plat, str(account.get("profile_dir") or "")),
        "gui_running": gui_running,
        "cli_locked": cli_locked,
        "can_run": allowed,
        "lock_reason": lock_reason,
    }


@app.get("/api/cli-accounts", dependencies=[Depends(require_token)])
async def list_cli_accounts(platform: Optional[str] = None) -> dict[str, Any]:
    rows = state.db.list_cli_accounts(platform=platform)
    return {"accounts": [_enrich_cli_account(r) for r in rows]}


@app.post("/api/cli-accounts/discover", dependencies=[Depends(require_token)])
async def discover_cli_accounts(request: Request) -> dict[str, Any]:
    existing = state.db.list_cli_accounts()
    added: list[dict[str, Any]] = []
    for candidate in _discover_local_agent_accounts():
        platform = str(candidate["platform"])
        endpoint_kind = str(candidate["endpoint_kind"])
        if any(
            str(row.get("platform") or "") == platform
            and str(row.get("endpoint_kind") or "") == endpoint_kind
            and str(row.get("profile_dir") or "") == ""
            for row in existing
        ):
            continue
        had_platform = any(str(row.get("platform") or "") == platform for row in existing)
        row = state.db.create_cli_account(
            platform=platform,
            label=str(candidate["label"]),
            profile_dir="",
            shares_gui_account=bool(candidate["shares_gui_account"]),
            gui_app_name=str(candidate.get("gui_app_name") or ""),
            is_active=False,
            endpoint_kind=endpoint_kind,
            account_source=str(candidate["account_source"]),
        )
        # Database creation keeps the first account active for normal manual
        # creation. Discovery records must remain inactive when no account for
        # this platform existed yet, so discovery never selects a main account.
        if not had_platform and row.get("is_active"):
            row = state.db.update_cli_account(row["id"], is_active=False) or row
        existing.append(row)
        added.append(row)
    state.db.audit(
        "cli_account_discover",
        detail=json.dumps(added, ensure_ascii=False),
        operator=plugin_operator(request),
    )
    return {
        "added": added,
        "accounts": [_enrich_cli_account(r) for r in state.db.list_cli_accounts()],
    }


@app.post("/api/cli-accounts", dependencies=[Depends(require_token)])
async def create_cli_account(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    platform = str(payload.get("platform") or "").strip().lower()
    if platform not in CLI_ACCOUNT_PLATFORMS:
        raise HTTPException(400, f"platform must be one of {sorted(CLI_ACCOUNT_PLATFORMS)}")
    label = str(payload.get("label") or "").strip()
    if not label:
        raise HTTPException(400, "label is required")
    isolated = bool(payload.get("isolated", True))
    profile_dir = str(payload.get("profile_dir") or "").strip()
    if isolated and not profile_dir:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", label).strip("-") or uuid.uuid4().hex[:6]
        profile_path = Path.home() / ".elysia-profiles" / platform / f"{slug}-{uuid.uuid4().hex[:4]}"
        profile_path.mkdir(parents=True, exist_ok=True)
        profile_dir = str(profile_path)
    shares_gui = bool(payload.get("shares_gui_account", not isolated))
    gui_app = str(payload.get("gui_app_name") or (DEFAULT_GUI_APPS.get(platform, "") if shares_gui else "")).strip()
    account_fields = _cli_account_fields(payload)
    row = state.db.create_cli_account(
        platform=platform,
        label=label,
        profile_dir=profile_dir,
        shares_gui_account=shares_gui,
        gui_app_name=gui_app,
        is_active=bool(payload.get("is_active", False)),
        **account_fields,
    )
    state.db.audit("cli_account_create", task_id=row["id"], detail=f"{platform}:{label}", operator=plugin_operator(request))
    return {"account": _enrich_cli_account(row)}


@app.put("/api/cli-accounts/{account_id}", dependencies=[Depends(require_token)])
async def update_cli_account(account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    account_fields = _cli_account_fields(payload, partial=True)
    allowed = {"label", "profile_dir", "shares_gui_account", "gui_app_name", "is_active", "account_group_id"}
    account_fields.update({key: value for key, value in payload.items() if key in allowed})
    updated = state.db.update_cli_account(account_id, **account_fields)
    if not updated:
        raise HTTPException(404, "cli account not found")
    return {"account": _enrich_cli_account(updated)}


@app.post("/api/cli-accounts/{account_id}/launch-terminal", dependencies=[Depends(require_token)])
async def launch_cli_account_terminal(account_id: str, request: Request) -> dict[str, Any]:
    account = state.db.get_cli_account(account_id)
    if not account:
        raise HTTPException(404, "cli account not found")
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 主控机上打开终端")
    allowed, reason = _check_cli_account_lock(str(account.get("platform") or ""), account)
    if not allowed:
        raise HTTPException(409, reason)
    plat = str(account.get("platform") or "").strip().lower()
    cmd_name = {"agy": "agy", "codex": "codex", "claude": "claude", "gemini": "gemini", "codebuddy": "codebuddy"}.get(plat, plat)
    profile_dir = str(account.get("profile_dir") or "").strip()
    if profile_dir:
        home = Path(profile_dir).expanduser()
        home.mkdir(parents=True, exist_ok=True)
        shell_cmd = f"export HOME={shlex.quote(str(home))}"
        if plat == "codex":
            codex_home = home / ".codex"
            codex_home.mkdir(parents=True, exist_ok=True)
            shell_cmd += f" CODEX_HOME={shlex.quote(str(codex_home))}"
        shell_cmd += f" && {cmd_name}"
    else:
        shell_cmd = cmd_name
    relay_url = str(account.get("relay_url") or "").strip()
    if account.get("account_source") == "relay" and relay_url:
        shell_cmd += f"; echo {shlex.quote('Relay: ' + relay_url)}"
    script = f'tell application "Terminal" to do script {json.dumps(shell_cmd)}'
    try:
        proc = await asyncio.create_subprocess_exec("osascript", "-e", script)
        code = await proc.wait()
    except OSError as exc:
        raise HTTPException(502, f"无法启动 macOS Terminal: {exc}") from None
    if code:
        raise HTTPException(502, "无法启动 macOS Terminal")
    state.db.audit("cli_account_launch_terminal", task_id=account_id, detail=f"{plat}:{account.get('label', '')}", operator=plugin_operator(request))
    return {"ok": True, "command": shell_cmd}


@app.post("/api/cli-accounts/{account_id}/activate", dependencies=[Depends(require_token)])
async def activate_cli_account(account_id: str) -> dict[str, Any]:
    updated = state.db.activate_cli_account(account_id)
    if not updated:
        raise HTTPException(404, "cli account not found")
    return {"account": _enrich_cli_account(updated)}


@app.delete("/api/cli-accounts/{account_id}", dependencies=[Depends(require_token)])
async def delete_cli_account(account_id: str) -> dict[str, Any]:
    if not state.db.delete_cli_account(account_id):
        raise HTTPException(404, "cli account not found")
    return {"deleted": True, "id": account_id}


@app.post("/api/cli-accounts/{account_id}/login", dependencies=[Depends(require_token)])
async def login_cli_account(account_id: str) -> dict[str, Any]:
    account = state.db.get_cli_account(account_id)
    if not account:
        raise HTTPException(404, "cli account not found")
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 主控机上打开终端登录")
    plat = account["platform"]
    cmd_name = {"agy": "agy", "codex": "codex", "claude": "claude", "gemini": "gemini", "codebuddy": "codebuddy"}.get(plat, plat)
    login_sub = "login" if plat in {"codex", "agy"} else ""
    profile_dir = str(account.get("profile_dir") or "").strip()
    if profile_dir:
        Path(profile_dir).expanduser().mkdir(parents=True, exist_ok=True)
        shell_cmd = f"export HOME={shlex.quote(str(Path(profile_dir).expanduser()))}"
        if plat == "codex":
            shell_cmd += f" CODEX_HOME={shlex.quote(str(Path(profile_dir).expanduser() / '.codex'))}"
        shell_cmd += f" && {cmd_name} {login_sub}".rstrip()
    else:
        shell_cmd = f"{cmd_name} {login_sub}".rstrip()
    script = f'tell application "Terminal" to do script {json.dumps(shell_cmd)}'
    proc = await asyncio.create_subprocess_exec("osascript", "-e", script)
    await proc.wait()
    await asyncio.create_subprocess_exec("open", "-a", "Terminal")
    return {"ok": True, "command": shell_cmd}

def _tailscale_target_ok(value: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if re.fullmatch(r"[0-9]{6,15}", value):
        return True
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    networks = ("100.64.0.0/10", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
    return any(addr in ipaddress.ip_network(net) for net in networks) or (addr.version == 6 and (addr.is_loopback or addr.is_private))

def _cached_tailscale_ip() -> str:
    ts = _find_tailscale_cli()
    if not ts:
        return ""
    try:
        result = subprocess.run([ts, "ip", "-4"], capture_output=True, text=True, timeout=1, check=False, shell=False)
        value = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
        return value if _tailscale_target_ok(value) and "." in value else ""
    except (OSError, subprocess.SubprocessError):
        return ""

def _find_tailscale_cli() -> str:
    found = shutil.which("tailscale")
    if found:
        return found
    candidate = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return candidate if os.path.exists(candidate) and os.access(candidate, os.X_OK) else ""

def _tailscale_status_map() -> dict[str, dict[str, Any]]:
    ts = _find_tailscale_cli()
    if not ts: return {}
    try:
        result = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=2, check=False, shell=False)
        data = json.loads(result.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError): return {}
    peers = data.get("Peer", {}) if isinstance(data, dict) else {}
    out = {}
    for p in peers.values() if isinstance(peers, dict) else []:
        if not isinstance(p, dict): continue
        ips = p.get("TailscaleIPs") or []
        ip = next((str(x) for x in ips if "." in str(x) and _tailscale_target_ok(str(x)) and ipaddress.ip_address(str(x)) in ipaddress.ip_network("100.64.0.0/10")), "")
        if ip:
            out[ip] = {"online": bool(p.get("Online")), "relay": str(p.get("Relay") or ""), "cur_addr": str(p.get("CurAddr") or ""), "direct": bool(p.get("CurAddr")), "last_seen": str(p.get("LastSeen") or ""), "os": str(p.get("OS") or ""), "host_name": str(p.get("HostName") or "")}
    return out

def _tailscale_ping(ip: str) -> dict[str, Any]:
    fallback = {"latency_ms": None, "route": "", "direct": None}
    try:
        if ipaddress.ip_address(ip) not in ipaddress.ip_network("100.64.0.0/10"): return fallback
    except ValueError: return fallback
    ts = _find_tailscale_cli()
    if not ts: return fallback
    try:
        r = subprocess.run([ts, "ping", "--c", "1", "--timeout", "2s", ip], capture_output=True, text=True, timeout=3.5, check=False, shell=False)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(r"via DERP\(([^)]+)\)\s+in\s+([0-9.]+)\s*ms", text)
        if m: return {"latency_ms": round(float(m.group(2))), "route": f"DERP({m.group(1)})", "direct": False}
        m = re.search(r"via ([0-9a-fA-F:.]+):\d+\s+in\s+([0-9.]+)\s*ms", text)
        if m: return {"latency_ms": round(float(m.group(2))), "route": "direct", "direct": True}
    except (OSError, subprocess.SubprocessError, ValueError): pass
    return fallback

def _rustdesk_running() -> bool:
    if sys.platform != "darwin": return False
    try: return subprocess.run(["pgrep", "-x", "RustDesk"], shell=False, timeout=1, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError): return False


@app.post("/api/local/open-app", dependencies=[Depends(require_token)])
async def local_open_app(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    app_id = payload.get("app")
    if not isinstance(app_id, str) or app_id not in LOCAL_APPS:
        raise HTTPException(400, "不支持的应用")
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 主控机上打开软件")
    app_name = LOCAL_APPS[app_id]
    for lock in state.active_cli_locks.values():
        if lock.get("shares_gui_account") and lock.get("gui_app_name") == app_name:
            raise HTTPException(409, f"检测到同账号 CLI（{lock.get('label')}）正在运行，为避免封号已阻止打开 {app_name} 桌面端。")
    state.db.audit("local_open_app", detail=app_id, operator=plugin_operator(request))
    protocol_skill = None
    if app_id in {"antigravity", "codex"} and (payload.get("from_duo") or payload.get("sync_skill")):
        try:
            protocol_skill = _install_protocol_skill([app_id])
        except Exception as exc:
            protocol_skill = {"error": str(exc)}
    try:
        process = await asyncio.create_subprocess_exec("open", "-a", app_name)
        code = await process.wait()
    except OSError:
        raise HTTPException(502, "无法启动 macOS open") from None
    if code:
        raise HTTPException(502, "打开失败，请检查主控机是否已安装该软件")
    return {"ok": True, "app": app_id, "protocol_skill": protocol_skill}


@app.post("/api/local/quit-app", dependencies=[Depends(require_token)])
async def local_quit_app(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    app_id = payload.get("app")
    if not isinstance(app_id, str) or app_id not in LOCAL_APPS:
        raise HTTPException(400, "不支持的应用")
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 主控机上关闭软件")
    app_name = LOCAL_APPS[app_id]
    state.db.audit("local_quit_app", detail=app_id, operator=plugin_operator(request))
    proc = await asyncio.create_subprocess_exec("osascript", "-e", f'tell application "{app_name}" to quit')
    await proc.wait()
    return {"ok": True, "app": app_id}

@app.post("/api/local/open-rustdesk", dependencies=[Depends(require_token)])
async def local_open_rustdesk(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    target = payload.get("target", "")
    if not isinstance(target, str):
        target = ""
    target = target.strip()
    if target and not _tailscale_target_ok(target):
        raise HTTPException(400, "无效的目标 IP 或 RustDesk ID")
    if sys.platform != "darwin":
        raise HTTPException(501, "仅支持在 macOS 主控机上打开 RustDesk")
    if not Path("/Applications/RustDesk.app").is_dir():
        raise HTTPException(404, "本机未安装 RustDesk")
    state.db.audit("local_open_rustdesk", detail=target, operator=plugin_operator(request))
    args = ("open", "-a", "RustDesk", f"rustdesk://connection/new/{target}") if target else ("open", "-a", "RustDesk")
    try:
        process = await asyncio.create_subprocess_exec(*args)
        code = await process.wait()
    except OSError:
        raise HTTPException(502, "无法启动 RustDesk") from None
    if code:
        raise HTTPException(502, "打开 RustDesk 失败")
    return {"ok": True, "target": target}

@app.get("/api/remote/info", dependencies=[Depends(require_token)])
async def remote_info() -> dict[str, Any]:
    mac_ip = _cached_tailscale_ip()
    tsmap = _tailscale_status_map(); peers = {}
    for slot in state.slots.values():
        public = state.public_slot(slot)
        sid = str(public.get("slot_id") or slot.get("slot_id") or ""); host = str(public.get("host_name") or public.get("hostname") or sid); ip = str(public.get("tailscale_ip") or "")
        valid = False
        try: valid = ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10")
        except ValueError: pass
        if not valid and not re.search(r"win|windows", f"{sid} {host}", re.I): continue
        ts = tsmap.get(ip, {}); status = str(slot.get("status") or "offline"); worker_status = status if status in {"idle","busy","offline"} else ("offline" if status != "online" else "idle")
        key = ip or host
        peers[key] = {"slot_id": sid, "host_name": host, "tailscale_ip": ip, "online": bool(status != "offline" or ts.get("online")), "worker_status": worker_status, "tailscale_online": ts.get("online") if ip in tsmap else None, "relay": str(ts.get("relay") or ""), "direct": ts.get("direct"), "last_seen": str(ts.get("last_seen") or "")}
    for ip, ts in tsmap.items():
        if ip == mac_ip or ip in peers: continue
        peers[ip] = {"slot_id":"", "host_name":ts.get("host_name") or ip, "tailscale_ip":ip, "online":bool(ts.get("online")), "worker_status":"none", "tailscale_online":bool(ts.get("online")), "relay":str(ts.get("relay") or ""), "direct":ts.get("direct"), "last_seen":str(ts.get("last_seen") or "")}
    return {"rustdesk_installed": sys.platform == "darwin" and Path("/Applications/RustDesk.app").is_dir(), "local_rustdesk_running": _rustdesk_running(), "mac_tailscale_ip": mac_ip, "dashboard_port": int(os.getenv("PORT", "8000")), "peers": list(peers.values())}

@app.get("/api/remote/probe", dependencies=[Depends(require_token)])
async def remote_probe(host: str, port: int = 21118) -> dict[str, Any]:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        raise HTTPException(400, "无效的目标地址") from None
    allowed = addr.is_loopback or addr.is_private or addr in ipaddress.ip_network("100.64.0.0/10")
    if port != 21118 or not allowed:
        raise HTTPException(400, "仅允许探测 RustDesk 21118 私有地址")
    reachable = False; tcp_ms = None; started = time.perf_counter()
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.5)
        writer.close()
        await writer.wait_closed()
        reachable = True
        tcp_ms = round((time.perf_counter() - started) * 1000)
    except (OSError, asyncio.TimeoutError):
        pass
    extra = {"latency_ms": None, "route": "", "direct": None}
    if addr in ipaddress.ip_network("100.64.0.0/10"): extra = await asyncio.to_thread(_tailscale_ping, host)
    return {"host": host, "port": port, "reachable": reachable, "tcp_ms": tcp_ms, **extra}


def _codex_tool_data(reply: dict[str, Any]) -> dict[str, Any]:
    result = reply.get("result", reply)
    if reply.get("error") or not isinstance(result, dict) or result.get("isError"):
        raise ValueError("MCP tool failed")
    data = result.get("structuredContent") or result
    if data is result and "content" in result:
        data = json.loads(next(item["text"] for item in result["content"] if item.get("type") == "text"))
    if not isinstance(data, dict) or not data or data.get("error"):
        raise ValueError("Invalid status")
    return data


def _codex_public_fields(data: dict[str, Any], config: dict[str, Any]) -> dict[str, str]:
    # Never forward tool envelopes, logs, environment or arbitrary nested values.
    secrets = _mcp_secrets(config)
    secrets.extend(str(v) for k, v in config.items() if re.search("token|secret|key|password", k, re.I))
    secrets.extend(v.split()[-1] for v in secrets.copy() if len(v.split()) > 1)
    fields = {}
    for key in ("version", "active_job_id", "job_id", "state", "status", "summary", "message"):
        value = data.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = _mcp_redact(str(value), secrets)
            if re.search(r"(?i)bearer\s|authorization|token|api[_-]?key|password|secret|sk-[\w-]{12,}", text):
                text = "[REDACTED]"
            fields[key] = text[:500]
    return fields


@app.get("/api/mcp/codex-pc/status", dependencies=[Depends(require_token)])
async def codex_pc_status() -> dict[str, Any]:
    config = _mcp_config_or_404("codex-pc")
    status = {"server": "codex-pc", "http_status": None, "version": None, "active_job_id": None, "raw_status": {}}

    async def probe():
        initialized, session = await _mcp_http_request(config, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "multi-agent-workbench", "version": "1.0.0"},
        })
        if initialized.get("error"):
            raise ValueError("MCP initialization failed")
        server_info = initialized.get("result", {}).get("serverInfo", {})
        await _mcp_http_request(config, "notifications/initialized", {}, session)

        async def call(name, arguments):
            reply, _ = await _mcp_http_request(config, "tools/call", {"name": name, "arguments": arguments}, session)
            return _codex_tool_data(reply)

        workspace = await call("workspace_info", {})
        job = workspace.get("active_job_id")
        fields = _codex_public_fields(workspace, config)
        status.update(version=fields.get("version") or _codex_public_fields(server_info, config).get("version"),
                      active_job_id=fields.get("active_job_id"), raw_status=fields)
        if job:
            task = await call("task_status", {"job_id": job})
            fields = _codex_public_fields(task, config)
            status["raw_status"] = fields
        phase = (fields.get("state") or fields.get("status") or "").strip().lower()
        phase = {"done": "completed", "success": "completed", "succeeded": "completed",
                 "error": "failed", "cancelled": "failed", "timeout": "stalled",
                 "queued": "running", "pending": "running", "busy": "running"}.get(phase, phase)
        if phase not in {"idle", "running", "completed", "failed", "stalled", "unavailable"}:
            phase = "unavailable" if job else "idle"
        status.update(state=phase, summary=fields.get("summary") or fields.get("message") or phase)

    try:
        await asyncio.wait_for(probe(), timeout=10)
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        code = detail.get("upstream_status") if isinstance(detail, dict) else None
        if code is None and getattr(exc, "status_code", None) in (401, 403):
            code = exc.status_code
        status["http_status"] = code
        if code == 401:
            status.update(state="unauthorized", summary="HTTP 401 · 未授权（请检查配置）")
        elif code == 403:
            status.update(state="forbidden", summary="HTTP 403 · 凭据可能已失效，请验证最新配置")
        elif isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)) or code in (408, 504) or getattr(exc, "status_code", None) == 504:
            status.update(state="stalled", summary="状态查询超时")
        else:
            status.update(state="unavailable", summary=f"HTTP {code} · 服务不可用" if code else "无法获取 codex-pc 状态")
    else:
        status["http_status"] = 200
    reason = status["summary"] if status["state"] in {"unauthorized", "forbidden", "stalled", "unavailable"} else ""
    health = (_config_id(config), reason)
    if _mcp_health.get("codex-pc") != health:
        _mcp_health["codex-pc"] = health
        for slot in list(state.slots.values()):
            if _matches_slot("codex-pc", config, slot):
                await state.slot_update(slot)
    return {**status, "checked_at": datetime.now(timezone.utc).isoformat()}


@app.get("/api/mcp/servers/{name}/tools", dependencies=[Depends(require_token)])
async def mcp_server_tools(name: str) -> dict[str, Any]:
    config = _mcp_config_or_404(name)
    if _mcp_transport(config) == "stdio":
        if name == "multi-agent-workbench":
            try:
                from .mcp_server import TOOLS
            except ImportError:
                from mcp_server import TOOLS
            return {"name": name, "transport": "stdio", "configured": True, "status": "local tools available", "tools": _mcp_redact(TOOLS, _mcp_secrets(config))}
        return {"name": name, "transport": "stdio", "configured": True, "status": "stdio service configured", "tools": []}
    try:
        initialized, session = await _mcp_http_request(config, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "multi-agent-workbench", "version": "1.0.0"}})
        await _mcp_http_request(config, "notifications/initialized", {}, session)
        listed, _ = await _mcp_http_request(config, "tools/list", {}, session)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "MCP tools discovery failed") from exc
    result = listed.get("result", listed) if isinstance(listed, dict) else {}
    return {"name": name, "transport": "http", "tools": _mcp_redact(result.get("tools", []) if isinstance(result, dict) else [], _mcp_secrets(config))}


@app.post("/api/mcp/servers/{name}/call", dependencies=[Depends(require_token)])
async def mcp_server_call(name: str, payload: dict[str, Any], request: Request) -> Any:
    config = _mcp_config_or_404(name)
    tool = str(payload.get("tool") or "").strip()
    arguments = payload.get("arguments", {})
    if not tool or not isinstance(arguments, dict):
        raise HTTPException(400, "tool and object arguments are required")
    if _mcp_transport(config) == "stdio":
        raise HTTPException(400, "stdio MCP tools are available locally and cannot be called by this bridge")
    try:
        value, session = await _mcp_http_request(config, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "multi-agent-workbench", "version": "1.0.0"}})
        await _mcp_http_request(config, "notifications/initialized", {}, session)
        result, _ = await _mcp_http_request(config, "tools/call", {"name": tool, "arguments": arguments}, session)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "MCP tool call failed") from exc
    operator = request.headers.get("X-Operator", "operator")[:200]
    state.db.audit("mcp_tool_call", task_id=name, detail=tool, operator=operator)
    return _mcp_redact(result, _mcp_secrets(config))


@app.get("/api/tasks", dependencies=[Depends(require_token)])
async def api_tasks(limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    return {"tasks": state.db.list_tasks(limit=limit)}


@app.get("/api/tasks/{task_id}", dependencies=[Depends(require_token)])
async def api_task(task_id: str) -> dict[str, Any]:
    task = state.db.get_task(task_id)
    if not task:
        raise HTTPException(404, "task not found")
    return task


@app.post("/api/tasks", dependencies=[Depends(require_token)])
async def create_manual_task(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    return await state.dispatch_command(str(payload.get("slot_id", "")), str(payload.get("command", "")), str(payload.get("subdir", "")), request.headers.get("X-Operator", "operator"), payload.get("timeout_seconds"))


def _terminal_slot(slot_id):
    slot = state.slots.get(slot_id)
    if not slot or not slot.get("ws") or slot.get("status") == "offline":
        raise HTTPException(409, "Worker 离线")
    if "pty" not in slot.get("capabilities", []):
        raise HTTPException(409, "请将 Worker 更新到支持 PTY 的版本")
    return slot


def _is_allowed_workspace_path(raw: str) -> Optional[Path]:
    try:
        base_root = Path(os.getenv("LOCAL_WORKSPACE") or os.getenv("WORKSPACE_ROOT") or ROOT.parent).expanduser().resolve()
        candidate = Path(raw).expanduser()
        target = (candidate if candidate.is_absolute() else (base_root / candidate)).resolve()
        if not target.is_dir() or target == Path("/"):
            return None
        if state.db.is_local_workspace(str(target)) or target.is_relative_to(base_root):
            return target
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _validated_chat_workspace(raw: Any) -> str:
    if raw == "":
        return ""
    allowed = _is_allowed_workspace_path(raw) if isinstance(raw, str) and raw.strip() else None
    if allowed is None:
        raise HTTPException(400, "未授权的工作区路径，请先引入本地文件夹")
    return str(allowed)


def _resolve_chat_cwd(subdir: str | None) -> str | None:
    base_root = Path(os.getenv("LOCAL_WORKSPACE") or os.getenv("WORKSPACE_ROOT") or ROOT.parent).expanduser().resolve()
    if not subdir:
        return str(base_root) if base_root.is_dir() else None
    if Path(str(subdir)).expanduser().is_absolute():
        return _validated_chat_workspace(str(subdir))
    target = (base_root / str(subdir)).resolve()
    try:
        target.relative_to(base_root)
    except ValueError as exc:
        raise HTTPException(400, "invalid subdir") from exc
    if not target.is_dir():
        raise HTTPException(404, "subdir not found")
    return str(target)


async def _slot_rpc(slot, payload: dict[str, Any], timeout: float = 12.0, required_cap: str = "git_diff") -> dict[str, Any]:
    if not slot.get("ws") or slot.get("status") == "offline":
        raise HTTPException(409, "Worker 离线")
    if required_cap not in slot.get("capabilities", []):
        detail = "该节点暂不支持目录扫描，请先同步 worker" if required_cap == "list_dirs" else "该节点暂不支持实时 Diff，请先同步 worker"
        raise HTTPException(409, detail)
    request_id = uuid.uuid4().hex
    future = asyncio.get_running_loop().create_future()
    future.slot_id = slot.get("slot_id")
    state.pending_rpcs[request_id] = future
    event = dict(payload, request_id=request_id)
    try:
        await slot["ws"].send_text(json.dumps(event, ensure_ascii=False))
        reply = await asyncio.wait_for(future, timeout=timeout)
    except asyncio.TimeoutError as exc:
        state.pending_rpcs.pop(request_id, None)
        raise HTTPException(504, "Worker RPC 超时") from exc
    except asyncio.CancelledError as exc:
        state.pending_rpcs.pop(request_id, None)
        raise HTTPException(409, "Worker 连接已断开") from exc
    except Exception as exc:
        state.pending_rpcs.pop(request_id, None)
        raise HTTPException(409, "Worker RPC 发送失败") from exc
    if not reply.get("ok"):
        if reply.get("status") == 409:
            detail = {"error": reply.get("error", "操作冲突")}
            if isinstance(reply.get("conflict_files"), list):
                detail["conflict_files"] = reply["conflict_files"]
            raise HTTPException(409, detail=detail)
        raise HTTPException(400, detail=reply.get("error", "Worker RPC 失败"))
    return reply


@app.get("/api/slots/{slot_id}/dirs", dependencies=[Depends(require_token)])
async def list_slot_dirs(slot_id: str, subdir: str = ""):
    slot = state.slots.get(slot_id)
    if not slot:
        raise HTTPException(404, "unknown slot")
    return await _slot_rpc(slot, {"type": "list_dirs_req", "subdir": subdir}, required_cap="list_dirs")


def _pty_context(slot_id: str, session_id: str | None):
    slot = _terminal_slot(slot_id)
    info = state.pty_sessions.get(slot_id, {}).get(session_id or "")
    if info is None and session_id:
        row = state.db.get_pty_session(session_id)
        if row and row.get("slot_id") == slot_id:
            info = row
    if info is None:
        info = state.pty_states.get(slot_id, {})
    cwd = str((info or {}).get("cwd") or slot.get("workspace") or "")
    branch = str((info or {}).get("branch") or "")
    return slot, cwd, branch


def _terminal_size(payload):
    size = {k: payload.get(k) for k in ("cols", "rows")}
    if any(type(n) is not int or not 1 <= n <= 1000 for n in size.values()):
        raise HTTPException(400, "cols/rows must be integers between 1 and 1000")
    return size


async def _send_terminal(slot, event):
    try:
        await slot["ws"].send_text(json.dumps(event, ensure_ascii=False))
    except Exception as exc:
        raise HTTPException(409, "PTY Worker 连接已断开") from exc
    return {"ok": True, "session_id": event["session_id"]}


@app.get("/api/pty/sessions", dependencies=[Depends(require_token)])
@app.get("/api/slots/{slot_id}/pty/sessions", dependencies=[Depends(require_token)])
async def pty_sessions(slot_id: Optional[str] = None):
    rows = {row["session_id"]: row for row in state.db.list_pty_sessions(slot_id)}
    for node, sessions in state.pty_sessions.items():
        if slot_id is None or node == slot_id:
            rows.update((sid, info) for sid, info in sessions.items() if info["status"] in PTY_ACTIVE)
    return {"sessions": sorted(rows.values(), key=lambda row: row["updated_at"], reverse=True)}


@app.get("/api/slots/{slot_id}/pty/status", dependencies=[Depends(require_token)])
async def pty_status(slot_id: str, session_id: Optional[str] = None):
    latest = state.pty_states.get(slot_id)
    if latest and (session_id is None or session_id == latest["session_id"]):
        return {"pty_state": latest, "buffered_output": state.pty_buffers.get(slot_id, b"").decode("utf8", "ignore"),
                "buffered_raw": state.pty_raw_buffers.get(slot_id, b"").decode("utf8", "ignore"),
                "seq": state.pty_seq.get(slot_id, 0)}
    info = state.pty_sessions.get(slot_id, {}).get(session_id)
    if info:
        key = slot_id, session_id
        return {"pty_state": info, "buffered_output": state.pty_session_buffers[key].decode("utf8", "ignore"),
                "buffered_raw": state.pty_session_raw_buffers[key].decode("utf8", "ignore"),
                "seq": state.pty_session_seq[key]}
    if session_id is None:
        recent = state.db.list_pty_sessions(slot_id, limit=1, include_output=True)
        row = recent[0] if recent else None
    else:
        row = state.db.get_pty_session(session_id)
    if row and row["slot_id"] == slot_id:
        return {"buffered_output": row.pop("output_text"), "buffered_raw": row.pop("output_raw"),
                "pty_state": dict(row, type="pty_state"), "seq": 0}
    if session_id is not None or slot_id not in state.slots:
        raise HTTPException(404, "unknown session or slot")
    return {"pty_state": {"status": "stopped", "session_id": None},
            "buffered_output": "", "buffered_raw": "", "seq": 0}


@app.get("/api/slots/{slot_id}/pty/diff", dependencies=[Depends(require_token)])
async def pty_diff(slot_id: str, session_id: Optional[str] = None, subdir: str = ""):
    slot, cwd, _branch = _pty_context(slot_id, session_id)
    if subdir:
        base = Path(str(slot.get("workspace") or cwd)).expanduser().resolve()
        target = (base / subdir).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise HTTPException(400, "invalid subdir") from exc
        if not target.is_dir():
            raise HTTPException(404, "subdir not found")
        cwd = str(target)
    return await _slot_rpc(slot, {"type": "git_diff_req", "cwd": cwd})


@app.post("/api/slots/{slot_id}/pty/worktree/merge", dependencies=[Depends(require_token)])
async def pty_worktree_merge(slot_id: str, payload: dict[str, Any]):
    slot, cwd, session_branch = _pty_context(slot_id, payload.get("session_id"))
    branch = str(payload.get("branch") or session_branch or "")
    try:
        return await _slot_rpc(slot, {"type": "worktree_merge_req", "cwd": cwd, "branch": branch})
    except HTTPException as exc:
        if exc.status_code == 409 and isinstance(exc.detail, dict):
            return JSONResponse(status_code=409, content=exc.detail)
        raise


@app.post("/api/slots/{slot_id}/pty/worktree/cleanup", dependencies=[Depends(require_token)])
async def pty_worktree_cleanup(slot_id: str, payload: dict[str, Any]):
    slot, cwd, session_branch = _pty_context(slot_id, payload.get("session_id"))
    branch = str(payload.get("branch") or session_branch or "")
    return await _slot_rpc(slot, {"type": "worktree_cleanup_req", "cwd": cwd,
                                  "branch": branch, "force": bool(payload.get("force", False))})


@app.post("/api/slots/{slot_id}/pty/start", dependencies=[Depends(require_token)])
async def pty_start(slot_id: str, request: Request, payload: dict[str, Any]):
    slot = _terminal_slot(slot_id)
    choices = [r["id"] for r in effective_backends(slot)
               if r["id"] in PTY_BACKENDS and r.get("installed") and r.get("available")]
    backend = payload.get("backend") or next(iter(choices), "")
    if backend not in choices and not (backend == "shell" and slot.get("pty_shell") is True):
        raise HTTPException(400, "PTY 后端不可用")
    max_pty = max(1, min(8, int(os.getenv("AGENT_MAX_PTY_PER_SLOT", "4"))))
    if state.active_pty_count(slot_id) >= max_pty:
        raise HTTPException(409, f"该节点最多同时运行 {max_pty} 个会话")
    subdir = payload.get("subdir", "")
    isolate = payload.get("use_worktree", True)
    if not isinstance(subdir, str) or len(subdir) > 4096 or type(isolate) is not bool:
        raise HTTPException(400, "invalid subdir or use_worktree")
    size = _terminal_size({"cols": 120, "rows": 32, **payload})
    sid = uuid.uuid4().hex
    state.db.audit("pty_start", slot.get("device_id"), slot_id, sid, detail=backend,
                   operator=plugin_operator(request))
    info = dict(type="pty_state", slot_id=slot_id, session_id=sid, backend=backend,
                status="starting", cwd="", exit_code=None)
    info["created_at"] = info["updated_at"] = time.time()
    key = slot_id, sid
    state.db.upsert_pty_session(info)
    state.pty_sessions.setdefault(slot_id, {})[sid] = info
    state.pty_session_buffers[key] = state.pty_session_raw_buffers[key] = b""
    state.pty_session_seq[key] = 0
    state._mirror_pty(slot_id, info)
    try:
        return await _send_terminal(slot, dict(type="pty_start", session_id=sid, backend=backend,
                                               subdir=subdir, use_worktree=isolate, **size))
    except HTTPException:
        await state._terminal_event(slot_id, dict(info, status="failed", error="Worker 已断开"))
        raise


async def _pty_control(slot_id, payload, kind, request=None, **fields):
    slot = _terminal_slot(slot_id)
    info = state.pty_states.get(slot_id, {})
    sid = payload.get("session_id", info.get("session_id"))
    if isinstance(sid, str) and sid != info.get("session_id"):
        info = state.pty_sessions.get(slot_id, {}).get(sid, {})
    if not isinstance(sid, str) or not sid or info.get("status") not in PTY_ACTIVE:
        raise HTTPException(409, "没有匹配的活跃会话")
    if kind == "pty_stop":
        state.db.audit(kind, slot.get("device_id"), slot_id, sid, detail=info["backend"],
                       operator=plugin_operator(request))
    return await _send_terminal(slot, dict(type=kind, session_id=sid, **fields))


@app.post("/api/slots/{slot_id}/pty/input", dependencies=[Depends(require_token)])
async def pty_input(slot_id: str, payload: dict[str, Any]):
    data = payload.get("data")
    newline = payload.get("append_newline", False)
    if not isinstance(data, str) or len(data) > 65536 or type(newline) is not bool:
        raise HTTPException(400, "invalid terminal input")
    return await _pty_control(slot_id, payload, "pty_input", data=data + ("\n" if newline else ""))


@app.post("/api/slots/{slot_id}/pty/resize", dependencies=[Depends(require_token)])
async def pty_resize(slot_id: str, payload: dict[str, Any]):
    return await _pty_control(slot_id, payload, "pty_resize", **_terminal_size(payload))


@app.post("/api/slots/{slot_id}/pty/stop", dependencies=[Depends(require_token)])
async def pty_stop(slot_id: str, request: Request, payload: dict[str, Any]):
    return await _pty_control(slot_id, payload, "pty_stop", request)


@app.post("/api/slots/{slot_id}/command", dependencies=[Depends(require_token)])
async def slot_command(slot_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    return await state.dispatch_command(slot_id, payload.get("command", ""), payload.get("subdir", ""), request.headers.get("X-Operator", "operator"), payload.get("timeout_seconds"))


@app.post("/api/slots/{slot_id}/ask", dependencies=[Depends(require_token)])
async def slot_ask(slot_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "prompt is required")
    subdir = str(payload.get("subdir") or "").strip()
    role = str(payload.get("role") or "coder").strip().lower() or "coder"
    operator = request.headers.get("X-Operator", "operator")
    task_id = uuid.uuid4().hex
    async with state.lock:
        slot = state.idle_slot(slot_id)
        backend = _dispatch_backend(slot, payload, {"api", "cli", "mcp"})
        agent_mode = "cli" if backend.startswith("cli:") else backend
        agent_cli = backend[4:] if agent_mode == "cli" else ""
        display_prompt, display_subdir = prompt, subdir
        if backend.startswith("mcp:"):
            name = backend[4:]
            config = _mcp_config_or_404(name)
            if not _matches_slot(name, config, slot):
                raise HTTPException(400, "MCP binding changed")
            secrets = _mcp_secrets(config) + [HUB_TOKEN]
            display_prompt, display_subdir, operator, role = _mcp_redact([prompt, subdir, operator, role], secrets)
        state.db.create_task(slot_id, f"[agent] {display_prompt[:160]}", display_subdir, task_id, status="running")
        state.db.audit("agent_ask_dispatch", slot["device_id"], slot_id, task_id, "normal", display_prompt[:300], operator)
        slot.update({
            "status": "busy",
            "current_task_id": task_id,
            "current_stage": role,
            "current_command": display_prompt[:160],
            "started_at": time.time(),
        })
        if backend.startswith("mcp:"):
            async def _run_mcp_ask():
                try:
                    await state.slot_update(slot)
                    await state.broadcast({"type": "log", "slot_id": slot_id, "task_id": task_id, "phase": "agent", "stream": "stdout", "line": f"正在通过 {name} MCP 询问 {slot_id}：{display_prompt}"})
                    init, session = await _mcp_http_request(config, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "multi-agent-workbench", "version": "1.0.0"}})
                    if init.get("error"):
                        raise ValueError("MCP initialization failed")
                    await _mcp_http_request(config, "notifications/initialized", {}, session)
                    args: dict[str, Any] = {"question": prompt}
                    if subdir:
                        args["project"] = subdir
                    res, _ = await _mcp_http_request(config, "tools/call", {"name": "ask_codex", "arguments": args}, session)
                    if res.get("error") or not isinstance(res.get("result"), dict) or res["result"].get("isError"):
                        raise ValueError("MCP tool failed")
                    items = res["result"].get("content") or []
                    text = "\n".join(str(x.get("text", "")) for x in items if isinstance(x, dict))
                    reply_text = _mcp_redact(text.strip(), secrets + [session]) or "MCP 已完成，无文本返回。"
                    status, exit_code = "succeeded", 0
                except Exception:
                    reply_text = "MCP 调用失败，请检查服务配置和工具支持"
                    status, exit_code = "failed", 1
                output = reply_text[:4000]
                finished = time.time()
                state.db.update_task(task_id, status=status, exit_code=exit_code, finished_at=finished,
                                     result=output if not exit_code else None, error=output if exit_code else None)
                await state.broadcast({"type": "log", "slot_id": slot_id, "task_id": task_id, "phase": "agent",
                                       "stream": "stderr" if exit_code else "stdout", "line": output})
                if slot.get("current_task_id") == task_id:
                    slot.update({"status": "idle", "current_task_id": None, "current_stage": "",
                                 "current_command": "", "finished_at": finished})
                await state.broadcast({"type": "task_done", "slot_id": slot_id, "task_id": task_id,
                                       "status": status, "exit_code": exit_code, "output": output,
                                       "slot": state.public_slot(slot)})
            asyncio.create_task(_run_mcp_ask())
            return {"task_id": task_id, "slot_id": slot_id, "status": "running", "kind": backend}
        message = {
            "type": "run_task",
            "task_id": task_id,
            "kind": "agent",
            "role": role,
            "subdir": subdir,
            "prompt": prompt,
            "agent_backend": backend,
            "agent_mode": agent_mode,
            "agent_cli": agent_cli,
        }
        try:
            await slot["ws"].send_json(message)
        except Exception as exc:
            state.db.audit("agent_ask_failed", slot["device_id"], slot_id, task_id, "normal", operator=operator)
            await state.disconnect_worker(slot["ws"], slot_id)
            raise HTTPException(502, "worker send failed") from exc
    await state.slot_update(slot)
    return {"task_id": task_id, "slot_id": slot_id, "status": "running", "kind": "agent"}


@app.post("/api/slots/{slot_id}/sync", dependencies=[Depends(require_token)])
async def slot_sync(slot_id: str) -> dict[str, Any]:
    slot = state.slots.get(slot_id)
    if not slot or not slot.get("ws"):
        raise HTTPException(404, "slot is offline")
    if slot.get("status") == "busy":
        raise HTTPException(409, "slot is busy")
    worker_dir = ROOT.parent / "worker"
    files: dict[str, str] = {}
    for name in ("worker.py", "agent_runner.py", "plugin_loader.py", "pty_manager.py"):
        path = worker_dir / name
        if path.is_file():
            files[name] = path.read_text(encoding="utf-8")
    if not files:
        raise HTTPException(500, "no worker files found on master")
    state.db.audit("sync_worker", slot["device_id"], slot_id)
    await slot["ws"].send_text(json.dumps({"type": "sync_worker", "files": files, "restart": True}, ensure_ascii=False))
    return {"ok": True, "slot_id": slot_id, "files": list(files.keys()), "status": "syncing"}


@app.post("/api/slots/{slot_id}/backend", dependencies=[Depends(require_token)])
async def slot_backend(slot_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    slot = state.slots.get(slot_id)
    if not slot:
        raise HTTPException(404, "slot not found")
    backend = _requested_backend(payload)
    rows = effective_backends(slot)
    if backend:
        _require_backend(rows, backend, {"api", "cli", "external", "mcp"})
    slot["manual_backend"] = bool(backend)
    _set_backend(slot, backend or _recommended_backend(rows, slot.get("slot_id")) or slot.get("default_backend", ""))
    old_binding = state.db.get_node_binding(slot_id)
    state.db.upsert_node_binding(slot_id, role=slot.get("role", "general"), backend=backend, device_id=slot.get("device_id", ""), display_name=(old_binding or {}).get("display_name", ""), workspace=(old_binding or {}).get("workspace") or slot.get("workspace", ""), is_default_planner=(old_binding or {}).get("is_default_planner", False), spawn_local=(old_binding or {}).get("spawn_local", False))
    state.db.audit("backend_pinned", slot_id, backend or "auto")
    await state.slot_update(slot)
    return {"slot": state.public_slot(slot), "backend": backend}


@app.post("/api/slots/{slot_id}/kill", dependencies=[Depends(require_token)])
async def slot_kill(slot_id: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    slot = state.slots.get(slot_id)
    if not slot or not slot.get("ws"):
        raise HTTPException(404, "slot is offline")
    task_id = (payload or {}).get("task_id") or slot.get("current_task_id")
    if not task_id:
        raise HTTPException(409, "slot has no active task")
    state.db.audit("kill_task", slot["device_id"], slot_id, task_id)
    await slot["ws"].send_text(json.dumps({"type": "kill_task", "task_id": task_id}))
    await state.broadcast({"type": "kill_requested", "slot_id": slot_id, "task_id": task_id})
    return {"task_id": task_id, "status": "kill_requested"}


@app.get("/api/approvals", dependencies=[Depends(require_token)])
async def api_approvals() -> dict[str, Any]:
    return {"approvals": state.list_approvals()}


@app.post("/api/approvals/{subtask_id}", dependencies=[Depends(require_token)])
async def resolve_approval(subtask_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        approval = await state.resolve_approval(
            subtask_id, str(payload.get("decision", "")), str(payload.get("feedback", "")),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"approval": approval, "approvals": state.list_approvals()}


_GUI_ACTIVE_JOB_STATUSES = {"queued", "pending_approval", "accepted", "running", "cancel_requested"}
_GUI_TERMINAL_JOB_STATUSES = {"succeeded", "failed", "cancelled", "unsupported", "manual_copy_required"}
_GUI_BUNDLE_IDS = {
    "chatgpt": "com.openai.chat",
    "codex": "com.openai.codex",
    "antigravity": "com.google.antigravity",
}


def _public_gui_job(job: dict[str, Any] | None, *, include_reply: bool = True) -> dict[str, Any] | None:
    if not job:
        return None
    result = {key: value for key, value in job.items() if key != "_prompt"}
    if not include_reply:
        result.pop("reply_text", None)
    return result


def _online_gui_bridges(app_profile: str | None = None) -> list[dict[str, Any]]:
    state._sweep_expired_gui_state()
    rows = []
    for bridge in state.db.list_gui_bridges():
        if bridge.get("status") not in {"online", "busy", "connected"}:
            continue
        if app_profile and app_profile not in (bridge.get("app_profiles") or []):
            continue
        if not state.gui_bridge_sockets.get(str(bridge.get("bridge_id") or "")):
            continue
        rows.append(bridge)
    return rows


async def _create_gui_job(payload: dict[str, Any], *, chat_id: str = "") -> tuple[dict[str, Any], bool]:
    state._sweep_expired_gui_state()
    incoming = dict(payload or {})
    if str(incoming.get("permission_mode") or "review").strip().lower() == "turbo":
        raise HTTPException(400, {"error_code": "unsupported", "message": "turbo permission mode is forbidden"})
    target = incoming.get("target") if isinstance(incoming.get("target"), dict) else {}
    app_profile = target.get("app_profile") or incoming.get("app_profile")
    if app_profile is not None:
        target = {"app_profile": app_profile}
        incoming["target"] = target
    idempotency = incoming.get("idempotency_key")
    if idempotency:
        existing = state.db.get_gui_job_by_idempotency_key(str(idempotency))
        if existing:
            return {"job": _public_gui_job(existing), "duplicate": True}, True
    requested_bridge_id = str(incoming.get("bridge_id") or "").strip()
    if requested_bridge_id:
        bridge = state.db.get_gui_bridge(requested_bridge_id)
        if not bridge or bridge.get("status") not in {"online", "busy", "connected"} or not state.gui_bridge_sockets.get(requested_bridge_id):
            raise HTTPException(409, {"error_code": "bridge_offline", "message": "GUI Bridge is offline"})
    else:
        candidates = _online_gui_bridges(str(app_profile or ""))
        if not candidates:
            # Distinguish a live Bridge that lacks the requested profile from
            # the completely disconnected case for callers and tests.
            if app_profile and _online_gui_bridges(None):
                raise HTTPException(400, {"error_code": "unsupported", "message": "No online GUI Bridge supports app_profile"})
            raise HTTPException(503, {"error_code": "no_online_bridge", "message": "No online GUI Bridge is available"})
        bridge = candidates[0]
        requested_bridge_id = str(bridge["bridge_id"])
    incoming["bridge_id"] = requested_bridge_id
    if not isinstance(incoming.get("target"), dict):
        incoming["target"] = {"app_profile": app_profile}
    try:
        normalized = validate_job_request(incoming, bridge)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    prompt = normalized["prompt"]
    account_id = str(normalized.get("account_id") or incoming.get("account_id") or "").strip()
    account_group_id = str(normalized.get("account_group_id") or incoming.get("account_group_id") or "").strip()
    account = state.db.get_cli_account(account_id) if account_id else None
    if account and not account_group_id:
        account_group_id = str(account.get("account_group_id") or "").strip()
    job_id = uuid.uuid4().hex
    allowed, reason = state._acquire_gui_lock(account_id, account_group_id, str(bridge.get("platform") or "macos"),
                                               normalized["target"]["app_profile"], job_id, int(normalized["timeout_seconds"]))
    if not allowed:
        state.db.audit("gui_job_account_busy", task_id=job_id,
                       detail=build_audit_detail(job_id=job_id, account_id=account_id,
                                                 account_group_id=account_group_id, error_code="account_busy", reason=reason))
        raise HTTPException(409, {"error_code": "account_busy", "message": reason})
    status = "pending_approval" if normalized["requires_user_approval"] else "queued"
    preview = redact_sensitive(prompt)[:240]
    try:
        job = state.db.create_gui_job(
            job_id=job_id, bridge_id=requested_bridge_id,
            external_session_id=str(normalized.get("external_session_id") or ""), chat_id=str(chat_id or incoming.get("chat_id") or ""),
            app_profile=normalized["target"]["app_profile"], bundle_id=str(incoming.get("bundle_id") or _GUI_BUNDLE_IDS.get(normalized["target"]["app_profile"], "")),
            window_title=str(incoming.get("window_title") or ""), account_id=account_id, account_group_id=account_group_id,
            prompt_hash=hash_text(prompt), prompt_preview=preview, prompt_len=len(prompt), permission_mode=normalized["permission_mode"],
            requires_user_approval=normalized["requires_user_approval"], timeout_seconds=int(normalized["timeout_seconds"]),
            idempotency_key=normalized["idempotency_key"], status=status, target_app=normalized["target"]["app_profile"],
        )
    except Exception:
        state._release_gui_lock(job_id)
        raise
    job["_prompt"] = prompt
    state.db.audit("gui_job_created", task_id=job_id,
                   detail=build_audit_detail(job_id=job_id, bridge_id=requested_bridge_id,
                                             app_profile=job["app_profile"], permission_mode=job["permission_mode"],
                                             requires_user_approval=job["requires_user_approval"], timeout_seconds=job["timeout_seconds"],
                                             idempotency_key=job["idempotency_key"], external_session_id=job.get("external_session_id"),
                                             account_id=account_id, account_group_id=account_group_id,
                                             prompt_hash=job["prompt_hash"], prompt_chars=job["prompt_len"]))
    if status == "pending_approval":
        state.db.audit("gui_job_approval_requested", task_id=job_id,
                       detail=build_audit_detail(job_id=job_id, bridge_id=requested_bridge_id,
                                                 app_profile=job["app_profile"], permission_mode="review",
                                                 prompt_hash=job["prompt_hash"], prompt_chars=job["prompt_len"]))
    if not await state.dispatch_gui_job(job):
        state.db.update_gui_job(job_id, status="failed", error_code="bridge_shutdown",
                                error_message="GUI Bridge disconnected before dispatch", retryable=True, finished_at=time.time())
        state._release_gui_lock(job_id)
        raise HTTPException(503, {"error_code": "bridge_shutdown", "message": "GUI Bridge disconnected before dispatch"})
    current = state.db.get_gui_job(job_id) or job
    current.pop("_prompt", None)
    return {"job": _public_gui_job(current), "duplicate": False}, False


async def _cancel_gui_job(job_id: str, reason: str = "user_cancelled") -> dict[str, Any]:
    job = state.db.get_gui_job(job_id)
    if not job:
        raise HTTPException(404, "GUI job not found")
    if job.get("status") in _GUI_TERMINAL_JOB_STATUSES:
        return job
    bridge_id = str(job.get("bridge_id") or "")
    ws = state.gui_bridge_sockets.get(bridge_id)
    bridge = state.db.get_gui_bridge(bridge_id)
    if not ws or not bridge or bridge.get("status") not in {"online", "busy", "connected"}:
        job = state.db.update_gui_job(job_id, status="cancelled", error_code="user_cancelled",
                                      error_message=str(reason or "user_cancelled")[:4096], retryable=False,
                                      finished_at=time.time()) or job
        state._release_gui_lock(job_id)
        return job
    state.db.update_gui_job(job_id, status="cancel_requested", error_code="user_cancelled", error_message=str(reason or "user_cancelled")[:4096])
    try:
        await ws.send_json({"type": "cancel_job", "protocol_version": "1.0", "message_id": uuid.uuid4().hex,
                            "sent_at": time.time(), "payload": {"job_id": job_id, "reason": reason or "user_cancelled"}})
    except Exception:
        state.db.update_gui_job(job_id, status="cancelled", error_code="user_cancelled", finished_at=time.time())
        state._release_gui_lock(job_id)
    return state.db.get_gui_job(job_id) or job


@app.get("/api/gui-bridges", dependencies=[Depends(require_token)])
async def list_gui_bridges() -> dict[str, Any]:
    state._sweep_expired_gui_state()
    bridges = []
    for bridge in state.db.list_gui_bridges():
        item = dict(bridge)
        last_seen = item.get("last_seen")
        item["heartbeat_age_seconds"] = max(0.0, time.time() - float(last_seen)) if last_seen else None
        item["current_job_count"] = sum(1 for job in state.db.list_gui_jobs_by_bridge(item["bridge_id"]) if job.get("status") in _GUI_ACTIVE_JOB_STATUSES)
        bridges.append(item)
    return {"bridges": bridges}


@app.get("/api/gui-bridges/jobs/{job_id}", dependencies=[Depends(require_token)])
@app.get("/api/gui-jobs/{job_id}", dependencies=[Depends(require_token)])
async def get_gui_job(job_id: str) -> dict[str, Any]:
    job = state.db.get_gui_job(job_id)
    if not job:
        raise HTTPException(404, "GUI job not found")
    return {"job": _public_gui_job(job)}


@app.post("/api/gui-bridges/jobs", dependencies=[Depends(require_token)])
@app.post("/api/gui-jobs", dependencies=[Depends(require_token)])
async def submit_gui_job(payload: dict[str, Any]) -> dict[str, Any]:
    result, duplicate = await _create_gui_job(payload)
    result["duplicate"] = duplicate
    return result


@app.post("/api/gui-bridges/jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
@app.post("/api/gui-jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
async def cancel_gui_job(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"job": _public_gui_job(await _cancel_gui_job(job_id, str((payload or {}).get("reason") or "user_cancelled")))}


@app.get("/api/gui-bridges/{bridge_id}/jobs/{job_id}", dependencies=[Depends(require_token)])
async def get_gui_bridge_job(bridge_id: str, job_id: str) -> dict[str, Any]:
    job = state.db.get_gui_job(job_id)
    if not job or str(job.get("bridge_id") or "") != str(bridge_id):
        raise HTTPException(404, "GUI job not found")
    return {"job": _public_gui_job(job)}


@app.get("/api/gui-bridges/{bridge_id}", dependencies=[Depends(require_token)])
async def get_gui_bridge(bridge_id: str) -> dict[str, Any]:
    bridge = state.db.get_gui_bridge(bridge_id)
    if not bridge:
        raise HTTPException(404, "GUI Bridge not found")
    return {"bridge": bridge, "jobs": [_public_gui_job(job, include_reply=False) for job in state.db.list_gui_jobs_by_bridge(bridge_id)]}


@app.websocket("/ws/gui-bridge")
async def gui_bridge_socket(ws: WebSocket):
    if not is_loopback_host(ws.client.host if ws.client else None):
        await ws.close(code=4403, reason="loopback only")
        return
    token = token_from_request(ws)
    if not HUB_TOKEN or token != HUB_TOKEN:
        await ws.close(code=4401, reason="invalid HUB_TOKEN")
        return
    await ws.accept()
    bridge_id = ""
    registered = False
    try:
        first = await ws.receive_json()
        if not isinstance(first, dict) or first.get("type") != "register":
            await ws.close(code=4400, reason="first message must be register")
            return
        payload = first.get("payload") if isinstance(first.get("payload"), dict) else first
        try:
            normalized = validate_register_payload(payload)
        except ValueError as exc:
            await ws.close(code=4400, reason=str(exc)[:120])
            return
        bridge_id = normalized["bridge_id"]
        old = state.gui_bridge_sockets.get(bridge_id)
        if old and old is not ws:
            try:
                await old.close(code=4000, reason="replaced")
            except Exception:
                pass
        now = time.time()
        state.gui_bridge_sockets[bridge_id] = ws
        state.gui_bridge_last_seen[bridge_id] = now
        state.db.upsert_gui_bridge(bridge_id, host_name=normalized["host_name"], platform=normalized["platform"],
                                   capabilities=normalized["capabilities"], app_profiles=normalized["app_profiles"],
                                   approval_modes=normalized["approval_modes"], status="online", last_seen=now)
        state.db.audit("gui_bridge_registered", task_id=bridge_id,
                       detail=build_audit_detail(bridge_id=bridge_id, host_name=normalized["host_name"],
                                                 platform=normalized["platform"], capabilities=normalized["capabilities"],
                                                 app_profiles=normalized["app_profiles"], approval_mode=normalized["approval_modes"][0]))
        registered = True
        await ws.send_json({"type": "registered", "protocol_version": "1.0", "message_id": uuid.uuid4().hex,
                            "sent_at": time.time(), "payload": {"bridge_id": bridge_id, "heartbeat_interval_seconds": 15.0,
                                                                  "heartbeat_timeout_seconds": 45.0, "approval_mode": normalized["approval_modes"][0]}})
        while True:
            message = await ws.receive_json()
            if not isinstance(message, dict):
                continue
            event_type = str(message.get("type") or "")
            data = message.get("payload") if isinstance(message.get("payload"), dict) else message
            state.gui_bridge_last_seen[bridge_id] = time.time()
            if event_type == "heartbeat":
                current = state.db.get_gui_bridge(bridge_id) or {}
                state.db.set_gui_bridge_status(bridge_id, "busy" if current.get("active_job_id") else "online", last_seen=time.time())
                await ws.send_json({"type": "heartbeat_ack", "protocol_version": "1.0", "message_id": uuid.uuid4().hex,
                                    "sent_at": time.time(), "payload": {"bridge_id": bridge_id, "server_time": time.time(),
                                                                          "active_job_id": current.get("active_job_id") or None}})
                continue
            job_id = str(data.get("job_id") or "")
            job = state.db.get_gui_job(job_id) if job_id else None
            if not job or str(job.get("bridge_id") or "") != bridge_id:
                continue
            if event_type == "job_result" and job.get("status") in _GUI_TERMINAL_JOB_STATUSES:
                continue
            if event_type == "job_accepted":
                state.db.update_gui_job(job_id, status="accepted")
                state.db.audit("gui_job_accepted", task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id))
            elif event_type == "job_approval_requested":
                state.db.update_gui_job(job_id, status="pending_approval")
                state.db.audit("gui_job_approval_requested", task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id))
            elif event_type == "job_approved":
                state.db.update_gui_job(job_id, status="accepted")
                state.db.audit("gui_job_approved", task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id))
            elif event_type == "job_rejected":
                state.db.update_gui_job(job_id, status="cancelled", error_code="user_rejected",
                                        error_message=str(data.get("reason") or "User rejected GUI job")[:4096], finished_at=time.time())
                state._release_gui_lock(job_id)
                state.db.audit("gui_job_rejected", task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id, error_code="user_rejected"))
            elif event_type == "job_started":
                state.db.update_gui_job(job_id, status="running", started_at=time.time())
                state.db.set_gui_bridge_status(bridge_id, "busy", active_job_id=job_id, last_seen=time.time())
                state.db.audit("gui_job_started", task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id, app_profile=job.get("app_profile"), prompt_hash=job.get("prompt_hash"), prompt_chars=job.get("prompt_len")))
            elif event_type == "job_result":
                result = normalize_job_result(data)
                reply = result.get("reply") or ""
                status = result["status"]
                error_code = result.get("error_code") or ""
                state.db.update_gui_job(job_id, status=status, reply_text=reply, reply_hash=hash_text(reply) if reply else "",
                                        reply_len=len(reply), error_code=error_code, error_message=result.get("error_message", ""),
                                        retryable=bool(status == "failed" and error_code not in {"user_cancelled", "user_rejected"}),
                                        finished_at=time.time())
                state._release_gui_lock(job_id)
                state.db.set_gui_bridge_status(bridge_id, "online", active_job_id="", last_seen=time.time())
                event = "gui_job_succeeded" if status == "succeeded" else ("gui_job_cancelled" if status == "cancelled" else "gui_job_failed")
                state.db.audit(event, task_id=job_id, detail=build_audit_detail(job_id=job_id, bridge_id=bridge_id,
                                                                                  status=status, error_code=error_code,
                                                                                  error_message=result.get("error_message", ""), reply_chars=len(reply)))
                if status == "succeeded" and reply:
                    chat_id = str(job.get("chat_id") or "")
                    if not chat_id and job.get("external_session_id"):
                        chat = state.db.get_master_chat_by_external_session_id(job["external_session_id"])
                        chat_id = str((chat or {}).get("chat_id") or "")
                    if chat_id and state.db.get_master_chat(chat_id, include_messages=False):
                        await _push_chat_message(chat_id, "assistant", reply, f"gui:{job.get('app_profile') or 'unknown'}")
                await ws.send_json({"type": "job_result_ack", "protocol_version": "1.0", "message_id": uuid.uuid4().hex,
                                   "sent_at": time.time(), "payload": {"job_id": job_id, "status": status,
                                                                         "error_code": error_code or None}})
            else:
                continue
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        if registered and bridge_id:
            if state.gui_bridge_sockets.get(bridge_id) is ws:
                state.gui_bridge_sockets.pop(bridge_id, None)
            state.gui_bridge_last_seen.pop(bridge_id, None)
            state.db.set_gui_bridge_status(bridge_id, "offline", active_job_id="", last_error="Bridge disconnected", last_seen=time.time())
            for job in state.db.list_gui_jobs_by_bridge(bridge_id):
                if job.get("status") in _GUI_ACTIVE_JOB_STATUSES:
                    state.db.update_gui_job(job["job_id"], status="failed", error_code="bridge_shutdown",
                                            error_message="Bridge disconnected before GUI job finished", retryable=True,
                                            finished_at=time.time())
                    state._release_gui_lock(job["job_id"])
            state.db.audit("gui_bridge_disconnected", task_id=bridge_id, detail=build_audit_detail(bridge_id=bridge_id))


@app.websocket("/ws/worker")
async def worker_socket(ws: WebSocket):
    token = token_from_request(ws)
    if not HUB_TOKEN:
        await ws.close(code=4403, reason="HUB_TOKEN is not configured")
        return
    if token != HUB_TOKEN and not (token and state.db.device_by_token(token_digest(token))):
        await ws.close(code=4401, reason="invalid worker token")
        return
    await ws.accept()
    registered = None
    try:
        while True:
            msg = await ws.receive_json()
            if isinstance(msg, dict):
                registered = await state.handle_worker_message(ws, msg, registered)
    except HTTPException:
        await ws.close(code=4403, reason="device registration denied")
    except WebSocketDisconnect:
        pass
    finally:
        await state.disconnect_worker(ws, registered)


@app.websocket("/ws/dashboard")
async def dashboard_socket(ws: WebSocket):
    token = token_from_request(ws)
    if not HUB_TOKEN:
        await ws.close(code=4403, reason="HUB_TOKEN is not configured")
        return
    if token != HUB_TOKEN:
        await ws.close(code=4401, reason="invalid HUB_TOKEN")
        return
    await ws.accept()
    state.dashboard_clients.add(ws)
    await ws.send_json(state.snapshot())
    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            event_type = msg.get("type")
            if event_type == "start_pipeline":
                try:
                    await state.orchestrator.start_pipeline(msg.get("requirement") or msg.get("description", ""), msg.get("repo_path", ""), msg.get("test_command", "pytest"), msg.get("max_rounds", 3), msg.get("model", ""), msg.get("agent_mode", ""), msg.get("agent_cli", ""), msg.get("target_slots") or [], bool(msg.get("require_approval", False)))
                except Exception as exc:
                    await ws.send_json({"type": "error", "error": str(exc)})
            elif event_type == "run_command":
                try:
                    await state.dispatch_command(str(msg.get("slot_id", "")), str(msg.get("command", "")), str(msg.get("subdir", "")))
                except HTTPException as exc:
                    await ws.send_json({"type": "error", "status": exc.status_code, "error": exc.detail})
            elif event_type == "kill_task":
                slot_id = str(msg.get("slot_id", ""))
                slot = state.slots.get(slot_id)
                if slot and slot.get("ws"):
                    task_id = msg.get("task_id") or slot.get("current_task_id")
                    state.db.audit("kill_task", slot["device_id"], slot_id, task_id)
                    await slot["ws"].send_text(json.dumps({"type": "kill_task", "task_id": task_id}))
            elif event_type == "refresh":
                await ws.send_json(state.snapshot())
            elif event_type == "resolve_approval":
                try:
                    approval = await state.resolve_approval(str(msg.get("subtask_id", "")), str(msg.get("decision", "")), str(msg.get("feedback", "")))
                    await ws.send_json({"type": "approval_resolved", "approval": approval})
                except (HTTPException, ValueError) as exc:
                    await ws.send_json({"type": "error", "error": str(exc)})
    except WebSocketDisconnect:
        pass
    finally:
        state.dashboard_clients.discard(ws)


def routing_role(value: str | None) -> str | None:
    if value in (None, "", "all"):
        return None
    if value not in ("planner", "coder", "reviewer", "general"):
        raise HTTPException(400, "invalid routing role")
    return value


@app.post("/v1/chat/completions", dependencies=[Depends(require_worker_token)])
async def chat_completions(request: Request):
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "request body must be JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("model", ""), str):
        raise HTTPException(400, "expected a chat request with an optional model ID")
    role = routing_role(payload.pop("role", None))
    # In automatic mode the worker's selection is a hint, not a pin. Resolve
    # against the selected provider again if rotation or failover changes it.
    if request.headers.get("X-Agent-Auto-Model") == "1":
        payload.pop("model", None)
    try:
        if payload.get("stream"):
            handle = await state.pool.open_stream(payload, role=role)
            return StreamingResponse(
                state.pool.iter_stream(handle), media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        status, headers, body = await state.pool.request_bytes(
            payload, method="POST", path="/v1/chat/completions", role=role,
        )
        return Response(content=body, status_code=status,
                        media_type=headers.get("content-type", "application/json").split(";", 1)[0])
    except UpstreamError as exc:
        return Response(content=exc.body, status_code=exc.status_code, media_type="application/json")
    except PoolCoolingError as exc:
        return JSONResponse({"error": {"message": str(exc), "type": "rate_limit_error"}},
                            status_code=503, headers={"Retry-After": str(max(1, math.ceil(exc.retry_after)))})
    except PoolError as exc:
        return JSONResponse({"error": {"message": str(exc), "type": "configuration_error"}}, status_code=503)


@app.get("/v1/models", dependencies=[Depends(require_worker_token)])
async def models(role: str | None = None):
    catalogue = await state.pool.available_models(routing_role(role))
    return {"object": "list", "data": [
        {"id": model, "object": "model", "owned_by": "provider"} for model in catalogue
    ]}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=HOST, port=PORT)
