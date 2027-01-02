"""SQLite persistence for pipelines, subtasks, logs, reviews, tasks and API providers."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import threading
import time
import uuid
import zlib
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

SENSITIVE_PERMISSIONS = frozenset({"system.service", "registry.write", "network.any", "credentials.read"})
DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "master.db"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value


def _pack_pty_output(value, limit):
    # Keep repetitive terminal redraws compact and binary control bytes safe in SQL dumps.
    if not value:
        return value
    data = zlib.compress(value[-limit:].encode("utf8"), level=1)
    return "zlib:" + base64.b64encode(data).decode("ascii")


def _pty_record(row):
    record = dict(row)
    for key in ("output_text", "output_raw"):
        value = record.get(key)
        if value and value.startswith("zlib:"):
            record[key] = zlib.decompress(base64.b64decode(value[5:])).decode("utf8")
    return record


class Database:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        raw = path or os.getenv("DB_PATH") or os.getenv("MASTER_DB") or DEFAULT_PATH
        self.path = Path(raw).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # sqlite3's own context manager commits or rolls back but does not close.
        with closing(sqlite3.connect(str(self.path), timeout=30)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn

    def init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS pty_sessions (
                    session_id TEXT PRIMARY KEY, slot_id TEXT NOT NULL, backend TEXT,
                    status TEXT, cwd TEXT, branch TEXT, transport TEXT, exit_code INTEGER,
                    error TEXT, output_text TEXT DEFAULT '', output_raw TEXT DEFAULT '',
                    created_at REAL, updated_at REAL
                );
                CREATE INDEX IF NOT EXISTS pty_slot_updated ON pty_sessions(slot_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS pty_updated ON pty_sessions(updated_at DESC);
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY, slot_id TEXT UNIQUE NOT NULL,
                    host_name TEXT, worker_version TEXT,
                    status TEXT NOT NULL DEFAULT 'active'
                        CHECK(status IN ('active','pending','disabled','revoked')),
                    token_hash TEXT UNIQUE, capabilities_json TEXT, plugin_versions_json TEXT,
                    last_seen REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS node_bindings (
                    slot_id TEXT PRIMARY KEY, role TEXT NOT NULL, backend TEXT NOT NULL DEFAULT '',
                    device_id TEXT NOT NULL DEFAULT '', display_name TEXT NOT NULL DEFAULT '',
                    workspace TEXT NOT NULL DEFAULT '', is_default_planner INTEGER NOT NULL DEFAULT 0,
                    spawn_local INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plugins (
                    plugin_id TEXT NOT NULL, slot_id TEXT NOT NULL, device_id TEXT NOT NULL,
                    name TEXT NOT NULL, version TEXT NOT NULL, permissions_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending_approval','enabled','disabled','rolled_back')),
                    manifest_json TEXT NOT NULL, previous_version TEXT, previous_manifest_json TEXT,
                    installed_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(slot_id, plugin_id)
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, event TEXT NOT NULL,
                    device_id TEXT, slot_id TEXT, task_id TEXT, risk TEXT, detail TEXT,
                    operator TEXT NOT NULL DEFAULT 'operator'
                );
                CREATE INDEX IF NOT EXISTS audit_device ON audit_logs(device_id, id);
                CREATE INDEX IF NOT EXISTS audit_slot ON audit_logs(slot_id, id);
                CREATE INDEX IF NOT EXISTS audit_task ON audit_logs(task_id, id);
                CREATE TABLE IF NOT EXISTS pipelines (
                    pipeline_id TEXT PRIMARY KEY, requirement TEXT NOT NULL,
                    repo_path TEXT NOT NULL, test_command TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '', max_rounds INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'queued',
                    planner_slot TEXT, reviewer_slot TEXT, planner_mode TEXT NOT NULL DEFAULT '', reviewer_mode TEXT NOT NULL DEFAULT '', plan_json TEXT, error TEXT, approval_required INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipelines_created ON pipelines(created_at DESC);
                CREATE TABLE IF NOT EXISTS subtasks (
                    subtask_id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id) ON DELETE CASCADE,
                    title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', files_json TEXT NOT NULL DEFAULT '[]', acceptance TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'coder', status TEXT NOT NULL DEFAULT 'queued', round INTEGER NOT NULL DEFAULT 0,
                    assigned_slot TEXT, workdir TEXT, command TEXT, test_output TEXT,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_subtasks_pipeline ON subtasks(pipeline_id, created_at);
                CREATE TABLE IF NOT EXISTS pipeline_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id TEXT, subtask_id TEXT,
                    slot_id TEXT, stream TEXT NOT NULL DEFAULT 'stdout', line TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipeline_logs_lookup ON pipeline_logs(pipeline_id, subtask_id, log_id);
                CREATE TABLE IF NOT EXISTS reviews (
                    review_id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id) ON DELETE CASCADE,
                    subtask_id TEXT REFERENCES subtasks(subtask_id) ON DELETE CASCADE, round INTEGER NOT NULL DEFAULT 0,
                    decision TEXT NOT NULL, feedback TEXT NOT NULL DEFAULT '', raw TEXT, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reviews_subtask ON reviews(subtask_id, round);
                CREATE TABLE IF NOT EXISTS pipeline_messages (
                    id INTEGER PRIMARY KEY, pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id) ON DELETE CASCADE,
                    subtask_id TEXT, sender_slot TEXT NOT NULL DEFAULT '', sender_role TEXT NOT NULL DEFAULT 'system',
                    target_slot TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'message', content TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipeline_messages_lookup ON pipeline_messages(pipeline_id, id);
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, slot_id TEXT NOT NULL, subdir TEXT NOT NULL DEFAULT '', command TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued', exit_code INTEGER, created_at REAL NOT NULL,
                    started_at REAL, finished_at REAL, duration_ms INTEGER, error TEXT, result TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
                CREATE TABLE IF NOT EXISTS providers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    api_key TEXT NOT NULL,
                    default_model TEXT NOT NULL DEFAULT '',
                    models_json TEXT NOT NULL DEFAULT '[]',
                    role_scope TEXT NOT NULL DEFAULT 'all',
                    priority INTEGER NOT NULL DEFAULT 100,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_providers_enabled_priority ON providers(enabled, priority, name);
                CREATE TABLE IF NOT EXISTS local_workspaces (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                    created_at REAL NOT NULL, last_used_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS master_chats (
                    chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, brain TEXT NOT NULL,
                    external_session_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS master_chat_messages (
                    id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES master_chats(chat_id) ON DELETE CASCADE,
                    role TEXT NOT NULL, brain TEXT NOT NULL DEFAULT '', content TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_master_chat_messages ON master_chat_messages(chat_id, id);
                CREATE TABLE IF NOT EXISTS worktrees (
                    id TEXT PRIMARY KEY, pipeline_id TEXT, subtask_id TEXT, slot_id TEXT,
                    repo_path TEXT NOT NULL, branch TEXT NOT NULL, worktree_path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','merged','conflict','removed')),
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_worktrees_pipeline ON worktrees(pipeline_id, status);
                CREATE TABLE IF NOT EXISTS diff_annotations (
                    id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL, subtask_id TEXT NOT NULL,
                    file_path TEXT NOT NULL, line_number INTEGER NOT NULL, comment TEXT NOT NULL,
                    author TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_diff_annotations_subtask ON diff_annotations(pipeline_id, subtask_id, resolved);
                CREATE TABLE IF NOT EXISTS cli_accounts (
                    id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    label TEXT NOT NULL,
                    endpoint_kind TEXT NOT NULL DEFAULT 'cli',
                    account_source TEXT NOT NULL DEFAULT 'official',
                    relay_url TEXT NOT NULL DEFAULT '',
                    profile_dir TEXT NOT NULL DEFAULT '',
                    account_group_id TEXT NOT NULL DEFAULT '',
                    shares_gui_account INTEGER NOT NULL DEFAULT 1,
                    gui_app_name TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 0,
                    calls INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    last_used_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cli_accounts_platform ON cli_accounts(platform, is_active DESC, created_at ASC);
                CREATE TABLE IF NOT EXISTS gui_bridges (
                    bridge_id TEXT PRIMARY KEY, host_name TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT 'macos',
                    capabilities_json TEXT NOT NULL DEFAULT '[]', app_profiles_json TEXT NOT NULL DEFAULT '[]',
                    approval_modes_json TEXT NOT NULL DEFAULT '["review"]', status TEXT NOT NULL DEFAULT 'offline',
                    active_job_id TEXT NOT NULL DEFAULT '', permission_state TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '', last_seen REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gui_bridges_status ON gui_bridges(status, last_seen DESC);
                CREATE TABLE IF NOT EXISTS gui_jobs (
                    job_id TEXT PRIMARY KEY, bridge_id TEXT NOT NULL, external_session_id TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '', app_profile TEXT NOT NULL, bundle_id TEXT NOT NULL DEFAULT '',
                    window_title TEXT NOT NULL DEFAULT '', account_id TEXT NOT NULL DEFAULT '', account_group_id TEXT NOT NULL DEFAULT '',
                    prompt_hash TEXT NOT NULL DEFAULT '', prompt_preview TEXT NOT NULL DEFAULT '', prompt_len INTEGER NOT NULL DEFAULT 0,
                    permission_mode TEXT NOT NULL DEFAULT 'review', requires_user_approval INTEGER NOT NULL DEFAULT 1,
                    timeout_seconds INTEGER NOT NULL DEFAULT 300, idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'queued', target_app TEXT NOT NULL DEFAULT '', reply_text TEXT NOT NULL DEFAULT '',
                    reply_hash TEXT NOT NULL DEFAULT '', reply_len INTEGER NOT NULL DEFAULT 0, error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '', retryable INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, started_at REAL, finished_at REAL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gui_jobs_bridge_status ON gui_jobs(bridge_id, status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_gui_jobs_chat ON gui_jobs(chat_id, created_at DESC);
                """
            )
            conn.execute("BEGIN IMMEDIATE")
            chat_columns = {row[1] for row in conn.execute("PRAGMA table_info(master_chats)")}
            if "workspace_path" not in chat_columns:
                conn.execute("ALTER TABLE master_chats ADD COLUMN workspace_path TEXT NOT NULL DEFAULT ''")
            if "permission_mode" not in chat_columns:
                conn.execute("ALTER TABLE master_chats ADD COLUMN permission_mode TEXT NOT NULL DEFAULT 'review'")
            pipeline_columns = {row[1] for row in conn.execute("PRAGMA table_info(pipelines)").fetchall()}
            if "model" not in pipeline_columns:
                conn.execute("ALTER TABLE pipelines ADD COLUMN model TEXT NOT NULL DEFAULT ''")
            if "approval_required" not in pipeline_columns:
                conn.execute("ALTER TABLE pipelines ADD COLUMN approval_required INTEGER NOT NULL DEFAULT 0")
            for column, definition in (("planner_slot", "TEXT"), ("reviewer_slot", "TEXT"), ("planner_mode", "TEXT NOT NULL DEFAULT ''"), ("reviewer_mode", "TEXT NOT NULL DEFAULT ''")):
                if column not in pipeline_columns:
                    conn.execute(f"ALTER TABLE pipelines ADD COLUMN {column} {definition}")
            audit_columns = {row[1] for row in conn.execute("PRAGMA table_info(audit_logs)").fetchall()}
            if "operator" not in audit_columns:
                conn.execute("ALTER TABLE audit_logs ADD COLUMN operator TEXT NOT NULL DEFAULT 'operator'")
            subtask_columns = {row[1] for row in conn.execute("PRAGMA table_info(subtasks)").fetchall()}
            if "description" not in subtask_columns:
                conn.execute("ALTER TABLE subtasks ADD COLUMN description TEXT NOT NULL DEFAULT ''")
            task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "result" not in task_columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN result TEXT")
            cli_account_columns = {row[1] for row in conn.execute("PRAGMA table_info(cli_accounts)").fetchall()}
            for column, definition in (
                ("endpoint_kind", "TEXT NOT NULL DEFAULT 'cli'"),
                ("account_source", "TEXT NOT NULL DEFAULT 'official'"),
                ("relay_url", "TEXT NOT NULL DEFAULT ''"),
                ("account_group_id", "TEXT NOT NULL DEFAULT ''"),
            ):
                if column not in cli_account_columns:
                    conn.execute(f"ALTER TABLE cli_accounts ADD COLUMN {column} {definition}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cli_accounts_group ON cli_accounts(account_group_id, shares_gui_account, is_active)")
            # Version 1 imports legacy keys once. Deleting the final provider
            # from the UI must not resurrect credentials on the next restart.
            if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                self._seed_env_providers(conn)
                if conn.execute("SELECT 1 FROM providers LIMIT 1").fetchone():
                    conn.execute("PRAGMA user_version=1")
            if conn.execute("PRAGMA user_version").fetchone()[0] < 2:
                self._seed_default_cli_accounts(conn)
                conn.execute("PRAGMA user_version=2")

    def list_node_bindings(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM node_bindings ORDER BY created_at ASC, slot_id ASC").fetchall()]

    def get_node_binding(self, slot_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM node_bindings WHERE slot_id=?", (slot_id,)).fetchone()
            return dict(row) if row else None

    def upsert_node_binding(self, slot_id: str, *, role: str, backend: str = "", device_id: str = "", display_name: str = "", workspace: str = "", is_default_planner: bool | None = None, spawn_local: bool | None = None) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            old = conn.execute("SELECT * FROM node_bindings WHERE slot_id=?", (slot_id,)).fetchone()
            vals = dict(old) if old else {"backend":"", "device_id":"", "display_name":"", "workspace":"", "is_default_planner":0, "spawn_local":0}
            vals.update(role=role, backend=backend, device_id=device_id, display_name=display_name, workspace=workspace)
            if is_default_planner is not None: vals["is_default_planner"] = int(bool(is_default_planner))
            if spawn_local is not None: vals["spawn_local"] = int(bool(spawn_local))
            if vals["is_default_planner"]: conn.execute("UPDATE node_bindings SET is_default_planner=0 WHERE slot_id!=?", (slot_id,))
            conn.execute("INSERT INTO node_bindings(slot_id,role,backend,device_id,display_name,workspace,is_default_planner,spawn_local,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(slot_id) DO UPDATE SET role=excluded.role,backend=excluded.backend,device_id=excluded.device_id,display_name=excluded.display_name,workspace=excluded.workspace,is_default_planner=excluded.is_default_planner,spawn_local=excluded.spawn_local,updated_at=excluded.updated_at", (slot_id, vals["role"], vals["backend"], vals["device_id"], vals["display_name"], vals["workspace"], vals["is_default_planner"], vals["spawn_local"], vals.get("created_at", now), now))
        return self.get_node_binding(slot_id)

    def delete_node_binding(self, slot_id: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("DELETE FROM node_bindings WHERE slot_id=?", (slot_id,)).rowcount > 0

    def get_default_planner_slot(self) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT slot_id FROM node_bindings WHERE is_default_planner=1 LIMIT 1").fetchone()
            return row[0] if row else ""

    def provision_device(self, device_id, slot_id, digest):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("""INSERT INTO devices(device_id,slot_id,token_hash,capabilities_json,
                            plugin_versions_json,created_at,updated_at) VALUES(?,?,?,'[]','{}',?,?)""",
                         (device_id, slot_id, digest, now, now))

    def register_device(self, device_id, slot_id, msg):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO devices(device_id,slot_id,host_name,worker_version,capabilities_json,
                                    plugin_versions_json,last_seen,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(device_id) DO UPDATE SET host_name=excluded.host_name,
                    worker_version=excluded.worker_version,capabilities_json=excluded.capabilities_json,
                    plugin_versions_json=excluded.plugin_versions_json,
                    last_seen=excluded.last_seen,updated_at=excluded.updated_at
                """, (device_id, slot_id, str(msg.get("host_name") or msg.get("hostname") or ""),
                      str(msg.get("worker_version", "")), json.dumps(msg.get("capabilities", [])),
                      json.dumps(msg.get("plugin_versions", {})), now, now, now))

    def touch_device(self, device_id):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE devices SET last_seen=?, updated_at=? WHERE device_id=?", (now, now, device_id))

    def device_by_token(self, digest):
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT device_id FROM devices WHERE token_hash=? AND status='active'",
                               (digest,)).fetchone()
            return row[0] if row else None

    def list_devices(self, device_id=None, slot_id=None):
        query, args = "SELECT * FROM devices", ()
        if device_id is not None:
            query, args = query + " WHERE device_id=?", (device_id,)
        elif slot_id is not None:
            query, args = query + " WHERE slot_id=?", (slot_id,)
        with self._lock, self._connect() as conn:
            devices = [dict(row) for row in conn.execute(query + " ORDER BY device_id", args)]
        for item in devices:
            item["has_token"] = bool(item.pop("token_hash"))
            for key in ("capabilities", "plugin_versions"):
                item[key] = json.loads(item.pop(key + "_json"))
        return devices

    def change_device(self, device_id, status, token_hash=None):
        with self._lock, self._connect() as conn:
            conn.execute("""UPDATE devices SET status=?, updated_at=?,
                token_hash=CASE WHEN ?='revoked' THEN NULL ELSE COALESCE(?,token_hash) END
                WHERE device_id=?""", (status, time.time(), status, token_hash, device_id))

    @staticmethod
    def _plugin(row):
        if row is None:
            return None
        item = dict(row)
        for key in ("permissions", "manifest", "previous_manifest"):
            raw = item.pop(key + "_json")
            item[key] = json.loads(raw) if raw else None
        item["sensitive_permissions"] = sorted(SENSITIVE_PERMISSIONS.intersection(item["permissions"]))
        return item

    def get_plugin(self, slot_id, plugin_id):
        with self._lock, self._connect() as conn:
            return self._plugin(conn.execute("SELECT * FROM plugins WHERE slot_id=? AND plugin_id=?",
                                             (slot_id, plugin_id)).fetchone())

    def list_plugins(self, slot_id, operator=None):
        with self._lock, self._connect() as conn:
            if operator:
                conn.execute("""INSERT INTO audit_logs(created_at,event,device_id,slot_id,operator)
                    SELECT ?, 'plugin_list', device_id, slot_id, ? FROM devices WHERE slot_id=?""",
                    (time.time(), operator, slot_id))
            return [self._plugin(row) for row in conn.execute(
                "SELECT * FROM plugins WHERE slot_id=? ORDER BY plugin_id", (slot_id,))]

    def _record_plugin(self, conn, row, event, operator):
        # Commit the change and its audit trail together. Keep manifest extras out of logs.
        plugin = self._plugin(row)
        if plugin:
            detail = {k: plugin[k] for k in ("plugin_id", "version", "permissions", "status")}
            conn.execute("""INSERT INTO audit_logs(created_at,event,device_id,slot_id,risk,detail,operator)
                         VALUES(?,?,?,?,?,?,?)""", (time.time(), event, plugin["device_id"], plugin["slot_id"],
                         "high_risk" if plugin["sensitive_permissions"] else "normal", _json(detail), operator))
        return plugin

    def upsert_plugin(self, slot_id, device_id, manifest, installed_by="operator", auto_enable=False):
        now = time.time()
        safe = SENSITIVE_PERMISSIONS.isdisjoint(manifest["permissions"])
        status = "enabled" if auto_enable and safe else "pending_approval"
        with self._lock, self._connect() as conn:
            row = conn.execute("""
                INSERT INTO plugins(slot_id,plugin_id,device_id,name,version,permissions_json,status,
                                    manifest_json,installed_by,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(slot_id,plugin_id) DO UPDATE SET
                    previous_version=CASE WHEN version<>excluded.version THEN version ELSE previous_version END,
                    previous_manifest_json=CASE WHEN version<>excluded.version THEN manifest_json ELSE previous_manifest_json END,
                    name=excluded.name,version=excluded.version,permissions_json=excluded.permissions_json,
                    status=excluded.status,manifest_json=excluded.manifest_json,
                    installed_by=excluded.installed_by,updated_at=excluded.updated_at
                RETURNING *""", (slot_id, manifest["id"], device_id, manifest["name"], manifest["version"],
                _json(manifest["permissions"]), status, _json(manifest), installed_by, now, now)).fetchone()
            return self._record_plugin(conn, row, "plugin_install", installed_by)

    def update_plugin_status(self, slot_id, plugin_id, status, operator="operator"):
        event = {"enabled": "plugin_enable", "disabled": "plugin_disable"}[status]
        with self._lock, self._connect() as conn:
            row = conn.execute("""UPDATE plugins SET status=?,updated_at=?
                WHERE slot_id=? AND plugin_id=? RETURNING *""",
                (status, time.time(), slot_id, plugin_id)).fetchone()
            return self._record_plugin(conn, row, event, operator)

    def rollback_plugin(self, slot_id, plugin_id, operator="operator"):
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self._plugin(conn.execute("SELECT * FROM plugins WHERE slot_id=? AND plugin_id=?",
                                                (slot_id, plugin_id)).fetchone())
            if not current:
                return None
            previous = current["previous_manifest"]
            if not previous:
                raise ValueError("no previous version")
            row = conn.execute("""UPDATE plugins SET version=previous_version, manifest_json=previous_manifest_json,
                name=?,permissions_json=?,previous_version=NULL,previous_manifest_json=NULL,
                status='rolled_back',updated_at=? WHERE slot_id=? AND plugin_id=? RETURNING *""",
                (previous["name"], _json(previous["permissions"]), time.time(), slot_id, plugin_id)).fetchone()
            return self._record_plugin(conn, row, "plugin_rollback", operator)

    def upsert_pty_session(self, info, output_text=None, output_raw=None):
        now = time.time()
        values = {key: info.get(key) for key in (
            "session_id", "slot_id", "backend", "status", "cwd", "branch", "transport",
            "exit_code", "error")}
        values.update(created_at=info.get("created_at", now), updated_at=info.get("updated_at", now),
                      text=_pack_pty_output(output_text, 65536),
                      raw=_pack_pty_output(output_raw, 131072))
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO pty_sessions (session_id, slot_id, backend, status, cwd, branch,
                    transport, exit_code, error, created_at, updated_at, output_text, output_raw)
                VALUES (:session_id, :slot_id, :backend, :status, :cwd, :branch, :transport,
                    :exit_code, :error, :created_at, :updated_at, COALESCE(:text,''), COALESCE(:raw,''))
                ON CONFLICT(session_id) DO UPDATE SET
                    backend=excluded.backend, status=excluded.status, cwd=excluded.cwd,
                    branch=excluded.branch, transport=excluded.transport, exit_code=excluded.exit_code,
                    error=excluded.error, updated_at=excluded.updated_at,
                    output_text=COALESCE(:text, output_text), output_raw=COALESCE(:raw, output_raw)
            """, values)

    def get_pty_session(self, session_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pty_sessions WHERE session_id=?", (session_id,)).fetchone()
            return _pty_record(row) if row else None

    def list_pty_sessions(self, slot_id=None, limit=50, *, include_output=False) -> list[dict]:
        columns = "*" if include_output else (
            "session_id, slot_id, backend, status, cwd, branch, transport, exit_code, "
            "error, created_at, updated_at")
        sql = f"SELECT {columns} FROM pty_sessions"
        params = []
        if slot_id is not None:
            sql += " WHERE slot_id=?"
            params.append(slot_id)
        with self._connect() as conn:
            return [_pty_record(row) for row in conn.execute(
                sql + " ORDER BY updated_at DESC, rowid DESC LIMIT ?", (*params, limit))]

    def stop_stale_pty_sessions(self):
        # A fresh HubState has no attached PTYs. Preserve the last activity ordering.
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE pty_sessions SET status='stopped', error='Worker 已断开' "
                         "WHERE status IN ('starting','running')")

    def mark_stale_tasks_interrupted(self):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE tasks SET status='interrupted', finished_at=?, error='Master 已重启，任务中断' "
                "WHERE status IN ('queued','running','busy')",
                (now,),
            )

    def audit(self, event, device_id=None, slot_id=None, task_id=None, risk=None, detail=None, operator='operator'):
        with self._lock, self._connect() as conn:
            conn.execute("""INSERT INTO audit_logs(created_at,event,device_id,slot_id,task_id,risk,detail,operator)
                            VALUES(?,?,?,?,?,?,?,?)""", (time.time(), event, device_id, slot_id, task_id, risk, detail, operator or 'operator'))

    # ----- GUI Bridge v3 persistence -------------------------------------

    @staticmethod
    def _gui_json(value: Any) -> str:
        if value is None:
            value = []
        return _json(value if not isinstance(value, tuple) else list(value))

    @staticmethod
    def _gui_bridge_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if not row:
            return None
        item = dict(row)
        for key in ("capabilities_json", "app_profiles_json", "approval_modes_json"):
            raw = item.pop(key, "[]")
            try:
                item[key[:-5]] = json.loads(raw) if isinstance(raw, str) else (raw or [])
            except (TypeError, ValueError):
                item[key[:-5]] = []
        return item

    @staticmethod
    def _gui_job_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if not row:
            return None
        item = dict(row)
        for key in ("requires_user_approval", "retryable"):
            item[key] = bool(item.get(key, 0))
        return item

    def mark_stale_gui_state_offline(self) -> dict[str, int]:
        """Converge in-flight GUI state after a Master restart."""
        now = time.time()
        message = "Master restarted before GUI job finished"
        with self._lock, self._connect() as conn:
            bridge_count = conn.execute(
                "UPDATE gui_bridges SET status='offline', active_job_id='', updated_at=? "
                "WHERE status IN ('online','busy','connected')", (now,)
            ).rowcount
            job_count = conn.execute(
                "UPDATE gui_jobs SET status='failed', error_code='bridge_shutdown', error_message=?, "
                "retryable=1, finished_at=?, updated_at=? "
                "WHERE status IN ('queued','pending_approval','accepted','running')",
                (message, now, now),
            ).rowcount
        return {"bridges": int(bridge_count), "jobs": int(job_count)}

    def upsert_gui_bridge(self, bridge_id: str, *, host_name: str = "", platform: str = "macos",
                          capabilities: Any = None, app_profiles: Any = None,
                          approval_modes: Any = None, status: str = "online",
                          active_job_id: str = "", permission_state: str = "",
                          last_error: str = "", last_seen: float | None = None) -> dict[str, Any]:
        now = time.time()
        seen = now if last_seen is None else float(last_seen)
        with self._lock, self._connect() as conn:
            old = conn.execute("SELECT created_at FROM gui_bridges WHERE bridge_id=?", (str(bridge_id),)).fetchone()
            conn.execute(
                """INSERT INTO gui_bridges(
                    bridge_id,host_name,platform,capabilities_json,app_profiles_json,approval_modes_json,
                    status,active_job_id,permission_state,last_error,last_seen,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(bridge_id) DO UPDATE SET host_name=excluded.host_name, platform=excluded.platform,
                    capabilities_json=excluded.capabilities_json, app_profiles_json=excluded.app_profiles_json,
                    approval_modes_json=excluded.approval_modes_json, status=excluded.status,
                    active_job_id=excluded.active_job_id, permission_state=excluded.permission_state,
                    last_error=excluded.last_error, last_seen=excluded.last_seen, updated_at=excluded.updated_at""",
                (str(bridge_id), str(host_name or "")[:256], str(platform or "macos")[:32],
                 self._gui_json(capabilities), self._gui_json(app_profiles), self._gui_json(approval_modes or ["review"]),
                 str(status or "offline"), str(active_job_id or ""), str(permission_state or "")[:128],
                 str(last_error or "")[:4096], seen, float(old[0]) if old else now, now),
            )
            row = conn.execute("SELECT * FROM gui_bridges WHERE bridge_id=?", (str(bridge_id),)).fetchone()
        return self._gui_bridge_row(row)  # type: ignore[return-value]

    def list_gui_bridges(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute("SELECT * FROM gui_bridges WHERE status=? ORDER BY updated_at DESC, bridge_id", (str(status),)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM gui_bridges ORDER BY updated_at DESC, bridge_id").fetchall()
            return [self._gui_bridge_row(row) for row in rows if row]  # type: ignore[misc]

    def get_gui_bridge(self, bridge_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM gui_bridges WHERE bridge_id=?", (str(bridge_id),)).fetchone()
            return self._gui_bridge_row(row)

    def set_gui_bridge_status(self, bridge_id: str, status: str, *, active_job_id: str | None = None,
                              permission_state: str | None = None, last_error: str | None = None,
                              last_seen: float | None = None) -> dict[str, Any] | None:
        fields: dict[str, Any] = {"status": str(status or "offline"), "updated_at": time.time()}
        if active_job_id is not None: fields["active_job_id"] = str(active_job_id or "")
        if permission_state is not None: fields["permission_state"] = str(permission_state or "")[:128]
        if last_error is not None: fields["last_error"] = str(last_error or "")[:4096]
        if last_seen is not None: fields["last_seen"] = float(last_seen)
        with self._lock, self._connect() as conn:
            if not conn.execute("SELECT 1 FROM gui_bridges WHERE bridge_id=?", (str(bridge_id),)).fetchone():
                return None
            conn.execute(f"UPDATE gui_bridges SET {', '.join(k+'=?' for k in fields)} WHERE bridge_id=?",
                         [*fields.values(), str(bridge_id)])
        return self.get_gui_bridge(bridge_id)

    def create_gui_job(self, *, bridge_id: str, external_session_id: str = "", chat_id: str = "",
                       app_profile: str, bundle_id: str = "", window_title: str = "",
                       account_id: str = "", account_group_id: str = "", prompt_hash: str = "",
                       prompt_preview: str = "", prompt_len: int = 0, permission_mode: str = "review",
                       requires_user_approval: bool = True, timeout_seconds: int = 300,
                       idempotency_key: str, status: str = "queued", target_app: str = "",
                       job_id: str | None = None, created_at: float | None = None) -> dict[str, Any]:
        now = time.time() if created_at is None else float(created_at)
        jid = str(job_id or uuid.uuid4().hex)
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO gui_jobs(
                    job_id,bridge_id,external_session_id,chat_id,app_profile,bundle_id,window_title,
                    account_id,account_group_id,prompt_hash,prompt_preview,prompt_len,permission_mode,
                    requires_user_approval,timeout_seconds,idempotency_key,status,target_app,reply_text,
                    reply_hash,reply_len,error_code,error_message,retryable,created_at,started_at,finished_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (jid, str(bridge_id), str(external_session_id or ""), str(chat_id or ""), str(app_profile or ""),
                 str(bundle_id or ""), str(window_title or ""), str(account_id or ""), str(account_group_id or ""),
                 str(prompt_hash or ""), str(prompt_preview or "")[:512], int(prompt_len or 0), str(permission_mode or "review"),
                 int(bool(requires_user_approval)), int(timeout_seconds), str(idempotency_key), str(status or "queued"),
                 str(target_app or app_profile or ""), "", "", 0, "", "", 0, now, None, None, now),
            )
        return self.get_gui_job(jid)  # type: ignore[return-value]

    def get_gui_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM gui_jobs WHERE job_id=?", (str(job_id),)).fetchone()
            return self._gui_job_row(row)

    def get_gui_job_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM gui_jobs WHERE idempotency_key=?", (str(idempotency_key),)).fetchone()
            return self._gui_job_row(row)

    def update_gui_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "bridge_id", "external_session_id", "chat_id", "app_profile", "bundle_id", "window_title",
            "account_id", "account_group_id", "prompt_hash", "prompt_preview", "prompt_len", "permission_mode",
            "requires_user_approval", "timeout_seconds", "status", "target_app", "reply_text", "reply_hash",
            "reply_len", "error_code", "error_message", "retryable", "started_at", "finished_at", "updated_at",
        }
        vals = {key: value for key, value in fields.items() if key in allowed}
        if not vals:
            return self.get_gui_job(job_id)
        if "requires_user_approval" in vals or "retryable" in vals:
            for key in ("requires_user_approval", "retryable"):
                if key in vals: vals[key] = int(bool(vals[key]))
        if "reply_text" in vals: vals["reply_text"] = str(vals["reply_text"] or "")[:64000]
        if "prompt_preview" in vals: vals["prompt_preview"] = str(vals["prompt_preview"] or "")[:512]
        if "error_message" in vals: vals["error_message"] = str(vals["error_message"] or "")[:4096]
        vals.setdefault("updated_at", time.time())
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE gui_jobs SET {', '.join(k+'=?' for k in vals)} WHERE job_id=?",
                         [*vals.values(), str(job_id)])
        return self.get_gui_job(job_id)

    def list_gui_jobs_by_bridge(self, bridge_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM gui_jobs WHERE bridge_id=? ORDER BY created_at DESC LIMIT ?",
                                (str(bridge_id), max(1, min(int(limit), 1000)))).fetchall()
            return [self._gui_job_row(row) for row in rows if row]  # type: ignore[misc]

    def get_master_chat_by_external_session_id(self, external_session_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM master_chats WHERE external_session_id=? LIMIT 1", (str(external_session_id or ""),)).fetchone()
            return dict(row) if row else None

    def list_local_workspaces(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM local_workspaces ORDER BY last_used_at DESC, created_at DESC")]

    def add_local_workspace(self, path: str, name: str = "") -> dict[str, Any]:
        now = time.time()
        name = name or Path(path).name or path
        with self._lock, self._connect() as conn:
            conn.execute("""INSERT INTO local_workspaces(id,name,path,created_at,last_used_at) VALUES(?,?,?,?,?)
                            ON CONFLICT(path) DO UPDATE SET name=excluded.name,last_used_at=excluded.last_used_at""",
                         (uuid.uuid4().hex, name, path, now, now))
            return dict(conn.execute("SELECT * FROM local_workspaces WHERE path=?", (path,)).fetchone())

    def get_local_workspace(self, workspace_id: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM local_workspaces WHERE id=?", (workspace_id,)).fetchone()
            return dict(row) if row else None

    def delete_local_workspace(self, workspace_id: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("DELETE FROM local_workspaces WHERE id=?", (workspace_id,)).rowcount > 0

    def is_local_workspace(self, path: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("SELECT 1 FROM local_workspaces WHERE path=?", (path,)).fetchone() is not None

    def update_master_chat_workspace(self, chat_id: str, workspace_path: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE master_chats SET workspace_path=?,updated_at=? WHERE chat_id=?",
                         (workspace_path, time.time(), chat_id))
        return self.get_master_chat(chat_id)

    def update_master_chat_permission_mode(self, chat_id: str, permission_mode: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE master_chats SET permission_mode=?,updated_at=? WHERE chat_id=?",
                         (permission_mode, time.time(), chat_id))
        return self.get_master_chat(chat_id)

    # ----- Unified master chat persistence -----
    def create_master_chat(self, brain: str, title: str | None = None, chat_id: str | None = None, workspace_path: str = "", permission_mode: str = "review") -> dict[str, Any]:
        chat_id = chat_id or uuid.uuid4().hex
        now = time.time()
        title = str(title or "新对话").strip() or "新对话"
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO master_chats(chat_id,title,brain,external_session_id,created_at,updated_at,workspace_path,permission_mode) VALUES(?,?,?,?,?,?,?,?)",
                         (chat_id, title, str(brain), "", now, now, workspace_path, permission_mode))
        return self.get_master_chat(chat_id, include_messages=False)

    def list_master_chats(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM master_chats ORDER BY updated_at DESC LIMIT ?", (max(1, min(int(limit), 1000)),))]

    def get_master_chat(self, chat_id: str, include_messages: bool = True) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM master_chats WHERE chat_id=?", (str(chat_id),)).fetchone()
            if not row:
                return None
            item = dict(row)
            if include_messages:
                item["messages"] = [dict(msg) for msg in conn.execute("SELECT * FROM master_chat_messages WHERE chat_id=? ORDER BY id", (str(chat_id),))]
            return item

    def add_master_chat_message(self, chat_id: str, role: str, content: str, brain: str = "") -> dict[str, Any]:
        content = str(content or "").strip()
        if not content:
            raise ValueError("content is required")
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("INSERT INTO master_chat_messages(chat_id,role,brain,content,created_at) VALUES(?,?,?,?,?) RETURNING *",
                               (str(chat_id), str(role or "user"), str(brain or ""), content, now)).fetchone()
            conn.execute("UPDATE master_chats SET updated_at=? WHERE chat_id=?", (now, str(chat_id)))
            return dict(row)

    def update_master_chat_session(self, chat_id: str, external_session_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE master_chats SET external_session_id=?, updated_at=? WHERE chat_id=?", (str(external_session_id or ""), time.time(), str(chat_id)))
        return self.get_master_chat(chat_id, include_messages=False)

    def rename_master_chat(self, chat_id: str, title: str) -> dict[str, Any] | None:
        title = str(title or "").strip()
        if not title:
            raise ValueError("title is required")
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE master_chats SET title=?, updated_at=? WHERE chat_id=?", (title[:120], time.time(), str(chat_id)))
        return self.get_master_chat(chat_id, include_messages=True)

    def delete_master_chat(self, chat_id: str) -> bool:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM master_chat_messages WHERE chat_id=?", (str(chat_id),))
            cur = conn.execute("DELETE FROM master_chats WHERE chat_id=?", (str(chat_id),))
            return cur.rowcount > 0

    def list_pending_master_chats(self, brain: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            params: list[Any] = []
            where = ""
            if brain:
                where = " WHERE c.brain=?"
                params.append(str(brain).strip().lower())
            rows = conn.execute(
                f"""SELECT c.*, m.id AS last_message_id, m.role AS last_role, m.content AS last_content, m.created_at AS last_created_at
                    FROM master_chats c
                    JOIN master_chat_messages m ON m.id = (
                        SELECT id FROM master_chat_messages WHERE chat_id=c.chat_id ORDER BY id DESC LIMIT 1
                    ){where}
                    AND m.role='user'
                    ORDER BY m.created_at ASC""" if where else
                """SELECT c.*, m.id AS last_message_id, m.role AS last_role, m.content AS last_content, m.created_at AS last_created_at
                    FROM master_chats c
                    JOIN master_chat_messages m ON m.id = (
                        SELECT id FROM master_chat_messages WHERE chat_id=c.chat_id ORDER BY id DESC LIMIT 1
                    )
                    WHERE m.role='user'
                    ORDER BY m.created_at ASC""",
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def list_audit(self, device_id=None, slot_id=None, task_id=None, limit=100):
        filters = {"device_id": device_id, "slot_id": slot_id, "task_id": task_id}
        values = {key: value for key, value in filters.items() if value is not None}
        where = " WHERE " + " AND ".join(key + "=?" for key in values) if values else ""
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM audit_logs" + where + " ORDER BY id DESC LIMIT ?", (*values.values(), limit))]

    def _seed_env_providers(self, conn: sqlite3.Connection) -> None:
        if conn.execute("SELECT 1 FROM providers LIMIT 1").fetchone():
            return
        raw_keys = os.getenv("API_KEYS") or os.getenv("DEEPSEEK_KEYS") or ""
        base_url = (os.getenv("API_BASE_URL") or os.getenv("DEEPSEEK_BASE_URL") or "").strip()
        keys = dict.fromkeys(key.strip() for key in raw_keys.split(",") if key.strip())
        if not keys or not base_url:
            return
        now = time.time()
        default_model = os.getenv("AGENT_MODEL", "").strip()
        for index, api_key in enumerate(keys, 1):
            provider_id = f"env-{index}"
            name = f"环境配置 {index}"
            conn.execute(
                """INSERT OR IGNORE INTO providers
                   (id,name,base_url,api_key,default_model,models_json,role_scope,priority,enabled,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (provider_id, name, base_url.rstrip("/"), api_key, default_model, "[]", "all", 100, 1, now, now),
            )

    @staticmethod
    def _decode(row: sqlite3.Row | Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        if "files_json" in result:
            try:
                result["files"] = json.loads(result.pop("files_json"))
            except Exception:
                result["files"] = []
        if result.get("plan_json"):
            try:
                result["plan"] = json.loads(result["plan_json"])
            except Exception:
                result["plan"] = result["plan_json"]
        if "models_json" in result:
            try:
                result["models"] = json.loads(result["models_json"] or "[]")
            except Exception:
                result["models"] = []
        if "enabled" in result:
            result["enabled"] = bool(result["enabled"])
        return result

    # ----- Provider CRUD -----
    def create_provider(self, provider: Mapping[str, Any] | None = None, **fields: Any) -> str:
        data = dict(provider or {})
        data.update(fields)
        provider_id = str(data.get("id") or uuid.uuid4().hex)
        name = str(data.get("name") or provider_id)
        base_url = str(data.get("base_url") or "").strip().rstrip("/")
        api_key = str(data.get("api_key") or "").strip()
        if not base_url or not api_key:
            raise ValueError("provider name, base_url and api_key are required")
        now = time.time()
        models = data.get("models", data.get("models_json", []))
        if isinstance(models, str):
            try:
                models = json.loads(models)
            except Exception:
                models = [models] if models else []
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO providers
                   (id,name,base_url,api_key,default_model,models_json,role_scope,priority,enabled,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (provider_id, name, base_url, api_key, str(data.get("default_model") or ""),
                 _json(list(models or [])), str(data.get("role_scope") or "all"), int(data.get("priority", 100)),
                 1 if data.get("enabled", True) else 0, now, now),
            )
        return provider_id

    def get_provider(self, provider_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            return self._decode(conn.execute("SELECT * FROM providers WHERE id=?", (provider_id,)).fetchone())

    def list_providers(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM providers"
        if enabled_only:
            query += " WHERE enabled=1"
        query += " ORDER BY priority ASC, name COLLATE NOCASE ASC, id ASC"
        with self._lock, self._connect() as conn:
            return [self._decode(row) for row in conn.execute(query).fetchall()]

    def update_provider(self, provider_id: str | Mapping[str, Any], **fields: Any) -> dict[str, Any] | None:
        if isinstance(provider_id, Mapping):
            data = dict(provider_id)
            provider_id = str(data.pop("id"))
            fields = {**data, **fields}
        allowed = {"name", "base_url", "api_key", "default_model", "models_json", "models", "role_scope", "priority", "enabled"}
        values: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "models":
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except Exception:
                        value = [value] if value else []
                key, value = "models_json", _json(list(value or []))
            elif key == "models_json" and not isinstance(value, str):
                value = _json(value)
            elif key == "enabled":
                value = 1 if value else 0
            elif key == "base_url":
                value = str(value).strip().rstrip("/")
            values[key] = value
        if not values:
            return self.get_provider(str(provider_id))
        values["updated_at"] = time.time()
        assignments = ", ".join(f"{key}=?" for key in values)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE providers SET {assignments} WHERE id=?", [*values.values(), str(provider_id)])
        return self.get_provider(str(provider_id))

    def delete_provider(self, provider_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM providers WHERE id=?", (provider_id,))
            return cursor.rowcount > 0

    def set_provider_enabled(self, provider_id: str, enabled: bool) -> dict[str, Any] | None:
        return self.update_provider(provider_id, enabled=enabled)

    # ----- Existing pipeline/task CRUD -----
    def create_pipeline(self, requirement, repo_path=None, test_command="", max_rounds=3, pipeline_id=None, model="", approval_required=False):
        if isinstance(requirement, dict):
            data = requirement; pipeline_id = data.get("pipeline_id") or pipeline_id; repo_path = data.get("repo_path", ""); test_command = data.get("test_command", ""); max_rounds = data.get("max_rounds", 3); model = data.get("model", model); approval_required = data.get("require_approval", approval_required); requirement = data.get("requirement", data.get("description", ""))
        pid = pipeline_id or uuid.uuid4().hex; now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO pipelines (pipeline_id,requirement,repo_path,test_command,model,max_rounds,status,approval_required,created_at,updated_at) VALUES (?,?,?,?,?,?,'queued',?,?,?)", (pid, requirement, repo_path, test_command, str(model or ""), max(0,int(max_rounds)), 1 if approval_required else 0, now, now))
        return pid

    def get_pipeline(self, pipeline_id, include_subtasks=True):
        with self._lock, self._connect() as conn:
            row = self._decode(conn.execute("SELECT * FROM pipelines WHERE pipeline_id=?", (pipeline_id,)).fetchone())
            if row and include_subtasks:
                row["subtasks"] = [self._decode(x) for x in conn.execute("SELECT * FROM subtasks WHERE pipeline_id=? ORDER BY created_at", (pipeline_id,)).fetchall()]
                row["reviews"] = [dict(x) for x in conn.execute("SELECT * FROM reviews WHERE pipeline_id=? ORDER BY review_id", (pipeline_id,)).fetchall()]
                row["messages"] = [dict(x) for x in conn.execute("SELECT * FROM pipeline_messages WHERE pipeline_id=? ORDER BY id", (pipeline_id,)).fetchall()]
            return row

    def add_pipeline_message(self, pipeline_id, subtask_id=None, sender_slot="", sender_role="system", target_slot="", kind="message", content=""):
        content = str(content or "").strip()
        if not content:
            raise ValueError("content is required")
        with self._lock, self._connect() as conn:
            return conn.execute(
                "INSERT INTO pipeline_messages(pipeline_id,subtask_id,sender_slot,sender_role,target_slot,kind,content,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (str(pipeline_id), subtask_id, str(sender_slot or ""), str(sender_role or "system"), str(target_slot or ""), str(kind or "message"), content, time.time()),
            ).lastrowid

    def list_pipeline_messages(self, pipeline_id, limit=1000):
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM pipeline_messages WHERE pipeline_id=? ORDER BY id LIMIT ?", (str(pipeline_id), max(1, min(int(limit), 5000)))).fetchall()]

    def list_pipelines(self, limit=100):
        with self._lock, self._connect() as conn: return [self._decode(x) for x in conn.execute("SELECT * FROM pipelines ORDER BY created_at DESC LIMIT ?", (max(1,min(int(limit),1000)),)).fetchall()]

    def update_pipeline(self, pipeline_id, **fields):
        if isinstance(pipeline_id, dict):
            data = pipeline_id; pipeline_id = data.get("pipeline_id"); fields = {**data, **fields}; fields.pop("pipeline_id", None)
        allowed={"requirement","repo_path","test_command","model","max_rounds","status","planner_slot","reviewer_slot","planner_mode","reviewer_mode","plan_json","error","approval_required"}; vals={k:(_json(v) if k=="plan_json" and not isinstance(v,str) else (1 if k=="approval_required" and v else 0 if k=="approval_required" else v)) for k,v in fields.items() if k in allowed}; vals["updated_at"]=time.time()
        with self._lock, self._connect() as conn: conn.execute(f"UPDATE pipelines SET {', '.join(k+'=?' for k in vals)} WHERE pipeline_id=?", [*vals.values(),pipeline_id])
        return self.get_pipeline(pipeline_id,False)

    def create_subtask(self,pipeline_id,title=None,files=None,acceptance="",role="coder",subtask_id=None,description=""):
        if isinstance(pipeline_id, dict):
            data = pipeline_id; subtask_id=data.get("subtask_id") or subtask_id; title=data.get("title",""); description=data.get("description",description); files=data.get("files",files); acceptance=data.get("acceptance",acceptance); role=data.get("role",role); pipeline_id=data.get("pipeline_id")
        sid=subtask_id or uuid.uuid4().hex; now=time.time()
        with self._lock, self._connect() as conn: conn.execute("INSERT INTO subtasks (subtask_id,pipeline_id,title,description,files_json,acceptance,role,status,round,assigned_slot,workdir,command,test_output,created_at,updated_at) VALUES (?,?,?,?,?,?,?,'queued',0,NULL,NULL,NULL,NULL,?,?)",(sid,pipeline_id,title,description,_json(list(files or [])),acceptance,role,now,now))
        return sid

    def get_subtask(self,sid):
        with self._lock, self._connect() as conn: return self._decode(conn.execute("SELECT * FROM subtasks WHERE subtask_id=?",(sid,)).fetchone())
    def list_subtasks(self,pipeline_id):
        with self._lock, self._connect() as conn: return [self._decode(x) for x in conn.execute("SELECT * FROM subtasks WHERE pipeline_id=? ORDER BY created_at",(pipeline_id,)).fetchall()]
    def update_subtask(self,sid,**fields):
        if isinstance(sid,dict):
            data=sid; sid=data.get("subtask_id"); fields={**data,**fields}; fields.pop("subtask_id",None); fields.pop("pipeline_id",None)
        allowed={"title","description","files_json","acceptance","role","status","round","assigned_slot","workdir","command","test_output"}; vals={k:(_json(v) if k=="files_json" and not isinstance(v,str) else v) for k,v in fields.items() if k in allowed}; vals["updated_at"]=time.time()
        with self._lock, self._connect() as conn: conn.execute(f"UPDATE subtasks SET {', '.join(k+'=?' for k in vals)} WHERE subtask_id=?",[*vals.values(),sid])
        return self.get_subtask(sid)
    def append_log(self,pipeline_id=None,subtask_id=None,slot_id=None,stream="stdout",line=""):
        with self._lock, self._connect() as conn: return conn.execute("INSERT INTO pipeline_logs(pipeline_id,subtask_id,slot_id,stream,line,created_at) VALUES(?,?,?,?,?,?)",(pipeline_id,subtask_id,slot_id,stream,str(line),time.time())).lastrowid
    def get_logs(self,pipeline_id=None,subtask_id=None,limit=5000):
        clauses=[]; args=[]
        if pipeline_id is not None: clauses.append("pipeline_id=?"); args.append(pipeline_id)
        if subtask_id is not None: clauses.append("subtask_id=?"); args.append(subtask_id)
        where=" WHERE "+" AND ".join(clauses) if clauses else ""
        with self._lock, self._connect() as conn: return [dict(x) for x in conn.execute(f"SELECT * FROM pipeline_logs{where} ORDER BY log_id LIMIT ?",[*args,max(1,int(limit))]).fetchall()]
    list_logs = get_logs
    list_pipeline_logs = get_logs
    def add_review(self,pipeline_id,subtask_id=None,round=0,decision="REJECT",feedback="",raw=None):
        if isinstance(pipeline_id,dict):
            data=pipeline_id; subtask_id=data.get("subtask_id"); round=data.get("round",data.get("attempt",0)); decision=data.get("decision",decision); feedback=data.get("feedback",feedback); raw=data.get("raw",raw); pipeline_id=data.get("pipeline_id")
        with self._lock, self._connect() as conn: return conn.execute("INSERT INTO reviews(pipeline_id,subtask_id,round,decision,feedback,raw,created_at) VALUES(?,?,?,?,?,?,?)",(pipeline_id,subtask_id,round,decision,feedback,_json(raw) if raw is not None else None,time.time())).lastrowid
    def list_reviews(self,pipeline_id=None,subtask_id=None):
        clauses=[]; args=[]
        if pipeline_id is not None: clauses.append("pipeline_id=?"); args.append(pipeline_id)
        if subtask_id is not None: clauses.append("subtask_id=?"); args.append(subtask_id)
        where=" WHERE "+" AND ".join(clauses) if clauses else ""
        with self._lock, self._connect() as conn: return [dict(x) for x in conn.execute(f"SELECT * FROM reviews{where} ORDER BY review_id",args).fetchall()]

    def create_worktree(self, repo_path, branch, worktree_path, pipeline_id=None, subtask_id=None, slot_id=None, status="active", worktree_id=None):
        wid = worktree_id or uuid.uuid4().hex; now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO worktrees(id,pipeline_id,subtask_id,slot_id,repo_path,branch,worktree_path,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (wid,pipeline_id,subtask_id,slot_id,str(repo_path),str(branch),str(worktree_path),status,now,now))
        return self.get_worktree(wid)
    def get_worktree(self, worktree_id):
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM worktrees WHERE id=?", (str(worktree_id),)).fetchone()
            return dict(row) if row else None
    def list_worktrees(self, pipeline_id=None, status=None):
        clauses=[]; args=[]
        if pipeline_id is not None: clauses.append("pipeline_id=?"); args.append(str(pipeline_id))
        if status is not None: clauses.append("status=?"); args.append(str(status))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock, self._connect() as conn: return [dict(x) for x in conn.execute("SELECT * FROM worktrees"+where+" ORDER BY created_at DESC", args).fetchall()]
    def update_worktree(self, worktree_id, **fields):
        allowed={"status","branch","worktree_path","repo_path","pipeline_id","subtask_id","slot_id"}; vals={k:v for k,v in fields.items() if k in allowed}; vals["updated_at"]=time.time()
        with self._lock, self._connect() as conn: conn.execute(f"UPDATE worktrees SET {', '.join(k+'=?' for k in vals)} WHERE id=?", [*vals.values(),str(worktree_id)])
        return self.get_worktree(worktree_id)
    def create_annotation(self, pipeline_id, subtask_id, file_path, line_number, comment, author="operator", annotation_id=None):
        aid=annotation_id or uuid.uuid4().hex; now=time.time()
        with self._lock, self._connect() as conn: conn.execute("INSERT INTO diff_annotations(id,pipeline_id,subtask_id,file_path,line_number,comment,author,resolved,created_at) VALUES(?,?,?,?,?,?,?,?,?)",(aid,str(pipeline_id),str(subtask_id),str(file_path),int(line_number),str(comment),str(author or "operator"),0,now))
        return self.get_annotation(aid)
    def get_annotation(self, annotation_id):
        with self._lock, self._connect() as conn:
            row=conn.execute("SELECT * FROM diff_annotations WHERE id=?",(str(annotation_id),)).fetchone(); return dict(row) if row else None
    def list_annotations(self, pipeline_id, subtask_id, unresolved_only=False):
        query="SELECT * FROM diff_annotations WHERE pipeline_id=? AND subtask_id=?"; args=[str(pipeline_id),str(subtask_id)]
        if unresolved_only: query += " AND resolved=0"
        query += " ORDER BY file_path,line_number,created_at"
        with self._lock, self._connect() as conn: return [dict(x) for x in conn.execute(query,args).fetchall()]
    def resolve_annotation(self, annotation_id):
        with self._lock, self._connect() as conn: conn.execute("UPDATE diff_annotations SET resolved=1 WHERE id=?",(str(annotation_id),))
        return self.get_annotation(annotation_id)
    def create_task(self,slot_id,command,subdir="",task_id=None,status="queued"):
        tid=task_id or uuid.uuid4().hex; now=time.time(); started=now if status in {"running","busy"} else None
        with self._lock, self._connect() as conn: conn.execute("INSERT INTO tasks(task_id,slot_id,subdir,command,status,created_at,started_at) VALUES(?,?,?,?,?,?,?)",(tid,slot_id,subdir,command,status,now,started))
        return tid
    def get_task(self,tid):
        with self._lock, self._connect() as conn:
            row=conn.execute("SELECT * FROM tasks WHERE task_id=?",(tid,)).fetchone(); return dict(row) if row else None
    def list_tasks(self,limit=100):
        with self._lock, self._connect() as conn: return [dict(x) for x in conn.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?",(max(1,min(int(limit),1000)),)).fetchall()]
    def update_task(self,tid,**fields):
        allowed={"status","exit_code","started_at","finished_at","duration_ms","error","result"}; vals={k:v for k,v in fields.items() if k in allowed}
        if "finished_at" in vals and "duration_ms" not in vals:
            old=self.get_task(tid)
            if old and old.get("started_at"): vals["duration_ms"]=max(0,int((float(vals["finished_at"])-float(old["started_at"]))*1000))
        if vals:
            with self._lock, self._connect() as conn: conn.execute(f"UPDATE tasks SET {', '.join(k+'=?' for k in vals)} WHERE task_id=?",[*vals.values(),tid])
        return self.get_task(tid)

    # ── CLI Subscription Accounts ─────────────────────────────────────────

    def _seed_default_cli_accounts(self, conn: sqlite3.Connection) -> None:
        if conn.execute("SELECT 1 FROM cli_accounts LIMIT 1").fetchone():
            return
        now = time.time()
        defaults = [
            ("cli-agy-default", "agy", "Antigravity 默认账号", "", 1, "Antigravity", 1),
            ("cli-codex-default", "codex", "Codex 默认账号", "", 1, "Codex", 1),
        ]
        for aid, platform, label, profile_dir, shares_gui, gui_app, is_active in defaults:
            conn.execute(
                "INSERT INTO cli_accounts(id,platform,label,profile_dir,shares_gui_account,gui_app_name,is_active,calls,failures,last_error,last_used_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,0,0,'',NULL,?,?)",
                (aid, platform, label, profile_dir, shares_gui, gui_app, is_active, now, now),
            )

    @staticmethod
    def _cli_account_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if not row:
            return None
        d = dict(row)
        d["shares_gui_account"] = bool(d.get("shares_gui_account", 1))
        d["is_active"] = bool(d.get("is_active", 0))
        return d

    def list_cli_accounts(self, platform: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if platform:
                rows = conn.execute(
                    "SELECT * FROM cli_accounts WHERE platform=? ORDER BY is_active DESC, created_at ASC",
                    (str(platform).strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM cli_accounts ORDER BY platform ASC, is_active DESC, created_at ASC"
                ).fetchall()
            return [self._cli_account_row(r) for r in rows if r]

    def get_cli_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM cli_accounts WHERE id=?", (str(account_id),)).fetchone()
            return self._cli_account_row(row)

    def get_active_cli_account(self, platform: str) -> dict[str, Any] | None:
        plat = str(platform or "").strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM cli_accounts WHERE platform=? ORDER BY is_active DESC, created_at ASC LIMIT 1",
                (plat,),
            ).fetchone()
            return self._cli_account_row(row)

    def create_cli_account(
        self,
        platform: str,
        label: str,
        profile_dir: str = "",
        shares_gui_account: bool = True,
        gui_app_name: str = "",
        is_active: bool = False,
        account_id: str | None = None,
        endpoint_kind: str = "cli",
        account_source: str = "official",
        relay_url: str = "",
        account_group_id: str = "",
    ) -> dict[str, Any]:
        plat = str(platform or "").strip().lower()
        aid = str(account_id or f"cli-{plat}-{uuid.uuid4().hex[:8]}").strip()
        now = time.time()
        with self._lock, self._connect() as conn:
            has_any = conn.execute("SELECT 1 FROM cli_accounts WHERE platform=? LIMIT 1", (plat,)).fetchone()
            active_flag = 1 if (is_active or not has_any) else 0
            if active_flag:
                conn.execute("UPDATE cli_accounts SET is_active=0 WHERE platform=?", (plat,))
            conn.execute(
                "INSERT INTO cli_accounts(id,platform,label,endpoint_kind,account_source,relay_url,profile_dir,account_group_id,shares_gui_account,gui_app_name,is_active,calls,failures,last_error,last_used_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?, ?,0,0,'',NULL,?,?)",
                (aid, plat, str(label).strip() or aid, str(endpoint_kind or "cli").strip().lower(),
                 str(account_source or "official").strip().lower(), str(relay_url or "").strip(), str(profile_dir or "").strip(),
                 str(account_group_id or "").strip(), int(bool(shares_gui_account)), str(gui_app_name or "").strip(), active_flag, now, now),
            )
        return self.get_cli_account(aid)  # type: ignore[return-value]

    def update_cli_account(self, account_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"label", "profile_dir", "shares_gui_account", "gui_app_name", "is_active", "endpoint_kind", "account_source", "relay_url", "account_group_id"}
        vals: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k in {"shares_gui_account", "is_active"}:
                vals[k] = int(bool(v))
            elif k in {"endpoint_kind", "account_source"}:
                vals[k] = str(v or "").strip().lower()
            elif k == "account_group_id":
                vals[k] = str(v or "").strip()
            else:
                vals[k] = str(v or "").strip()
        if not vals:
            return self.get_cli_account(account_id)
        vals["updated_at"] = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT * FROM cli_accounts WHERE id=?", (str(account_id),)).fetchone()
            if not cur:
                return None
            if vals.get("is_active") == 1:
                conn.execute("UPDATE cli_accounts SET is_active=0 WHERE platform=?", (cur["platform"],))
            conn.execute(
                f"UPDATE cli_accounts SET {', '.join(k + '=?' for k in vals)} WHERE id=?",
                [*vals.values(), str(account_id)],
            )
        return self.get_cli_account(account_id)

    def activate_cli_account(self, account_id: str) -> dict[str, Any] | None:
        return self.update_cli_account(account_id, is_active=True)

    def delete_cli_account(self, account_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT platform, is_active FROM cli_accounts WHERE id=?", (str(account_id),)).fetchone()
            if not cur:
                return False
            conn.execute("DELETE FROM cli_accounts WHERE id=?", (str(account_id),))
            if cur["is_active"]:
                nxt = conn.execute(
                    "SELECT id FROM cli_accounts WHERE platform=? ORDER BY created_at ASC LIMIT 1",
                    (cur["platform"],),
                ).fetchone()
                if nxt:
                    conn.execute("UPDATE cli_accounts SET is_active=1 WHERE id=?", (nxt["id"],))
            return True

    def record_cli_account_usage(self, account_id: str, ok: bool, error: str = "") -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            if ok:
                conn.execute(
                    "UPDATE cli_accounts SET calls=calls+1, last_error='', last_used_at=?, updated_at=? WHERE id=?",
                    (now, now, str(account_id)),
                )
            else:
                conn.execute(
                    "UPDATE cli_accounts SET calls=calls+1, failures=failures+1, last_error=?, last_used_at=?, updated_at=? WHERE id=?",
                    (str(error or "")[:300], now, now, str(account_id)),
                )
