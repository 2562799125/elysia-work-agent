"""Small stdio MCP/JSON-RPC bridge for an external orchestration Agent.

It intentionally has no MCP SDK dependency. The server accepts both the
newline-delimited JSON-RPC format useful for shell debugging and the standard
``Content-Length`` framed stdio transport used by MCP clients.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any, BinaryIO
from urllib.parse import quote, urlsplit

import httpx


MASTER_HTTP_URL = os.getenv("MASTER_HTTP_URL", "http://127.0.0.1:8000").rstrip("/")
HUB_TOKEN = os.getenv("HUB_TOKEN", "")


TOOLS: list[dict[str, Any]] = [
    {"name": "list_slots", "description": "查看所有 Mac/Windows Worker 槽位状态和最近日志", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_plugins", "description": "查看指定 Worker 槽位已安装的插件", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}}}},
    {"name": "slot_health", "description": "查看指定 Worker 槽位健康状态", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}}}},
    {"name": "run_slot_command", "description": "向指定 Worker 槽位下发一条命令", "inputSchema": {"type": "object", "required": ["slot_id", "command"], "properties": {"slot_id": {"type": "string"}, "command": {"type": "string"}, "subdir": {"type": "string"}, "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600}}}},
    {"name": "start_pipeline", "description": "发起 Planner/Coder/Reviewer 协同流水线", "inputSchema": {"type": "object", "required": ["requirement", "repo_path"], "properties": {"requirement": {"type": "string"}, "repo_path": {"type": "string"}, "test_command": {"type": "string"}, "target_slots": {"type": "array", "items": {"type": "string"}}, "model": {"type": "string"}, "agent_backend": {"type": "string"}, "planner_mode": {"type": "string", "enum": ["", "external"]}, "reviewer_mode": {"type": "string", "enum": ["", "external"]}, "require_approval": {"type": "boolean"}}}},
    {"name": "get_pipeline_status", "description": "查看流水线、子任务、日志和审查意见", "inputSchema": {"type": "object", "required": ["pipeline_id"], "properties": {"pipeline_id": {"type": "string"}}}},
    {"name": "list_pending_reviews", "description": "读取全部等待 Reviewer 审查的任务与审查包", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "post_pipeline_message", "description": "向流水线 Agent 群聊发送一条消息", "inputSchema": {"type": "object", "required": ["pipeline_id", "content"], "properties": {"pipeline_id": {"type": "string"}, "content": {"type": "string"}, "sender_role": {"type": "string"}, "sender_slot": {"type": "string"}, "target_slot": {"type": "string"}, "subtask_id": {"type": "string"}}}},
    {"name": "submit_plan", "description": "由外部 Planner 提交流水线子任务规划", "inputSchema": {"type": "object", "required": ["pipeline_id", "subtasks"], "properties": {"pipeline_id": {"type": "string"}, "subtasks": {"type": "array"}, "planner_slot": {"type": "string"}}}},
    {"name": "submit_review", "description": "由外部 Reviewer 提交子任务 PASS 或 REJECT 审查结果", "inputSchema": {"type": "object", "required": ["pipeline_id", "subtask_id", "decision"], "properties": {"pipeline_id": {"type": "string"}, "subtask_id": {"type": "string"}, "decision": {"type": "string", "enum": ["PASS", "REJECT"]}, "feedback": {"type": "string"}, "reviewer_slot": {"type": "string"}}}},
    {"name": "resolve_approval", "description": "批准、打回重修或终止等待人工确认的子任务", "inputSchema": {"type": "object", "required": ["subtask_id", "decision"], "properties": {"subtask_id": {"type": "string"}, "decision": {"type": "string", "enum": ["approve", "rework", "terminate"]}, "feedback": {"type": "string"}}}},
    {"name": "sync_worker", "description": "将 Mac 最新的 worker.py 和 agent_runner.py 远程推送到指定在线 Worker 并自动重启", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}}}},
    {"name": "get_task_status", "description": "查看单条任务详情", "inputSchema": {"type": "object", "required": ["task_id"], "properties": {"task_id": {"type": "string"}}}},
    {"name": "tail_slot_logs", "description": "查看槽位内存中的最近日志", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}}},
    {"name": "get_task_diff", "description": "查看指定槽位当前工作区的 Git Diff", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}, "subdir": {"type": "string"}}}},
    {"name": "cancel_task", "description": "请求终止指定槽位的当前任务", "inputSchema": {"type": "object", "required": ["slot_id"], "properties": {"slot_id": {"type": "string"}, "task_id": {"type": "string"}}}},
    {"name": "list_gui_bridges", "description": "查看已注册 GUI Bridge 的状态、能力和支持的应用档案", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "submit_gui_message", "description": "通过 Master 向受控 GUI Bridge 提交消息", "inputSchema": {"type": "object", "required": ["target", "prompt"], "properties": {"target": {"type": "object", "required": ["app_profile"], "properties": {"app_profile": {"type": "string"}}}, "prompt": {"type": "string"}, "permission_mode": {"type": "string", "enum": ["review", "auto"]}, "requires_user_approval": {"type": "boolean"}, "timeout_seconds": {"type": "integer", "minimum": 10, "maximum": 900}, "idempotency_key": {"type": "string"}, "external_session_id": {"type": "string"}, "account_id": {"type": "string"}, "account_group_id": {"type": "string"}}}},
    {"name": "get_gui_job_status", "description": "查询 GUI Bridge 任务状态和结果摘要", "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}}}},
    {"name": "cancel_gui_job", "description": "取消 GUI Bridge 任务", "inputSchema": {"type": "object", "required": ["job_id"], "properties": {"job_id": {"type": "string"}, "reason": {"type": "string"}}}},
]


class MCPBridge:
    def __init__(self, base_url: str = MASTER_HTTP_URL, token: str = HUB_TOKEN, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, headers={"Authorization": f"Bearer {token}", "X-Operator": "mcp"}, timeout=timeout, trust_env=False)

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.ConnectError:
            if _is_loopback_master_url(self.base_url):
                _ensure_local_master_started(self.base_url)
                response = self.client.request(method, path, **kwargs)
            else:
                raise
        if response.status_code >= 400:
            try:
                detail = response.json()
            except Exception:
                detail = response.text
            raise RuntimeError(f"Master HTTP {response.status_code}: {detail}")
        return response.json()


    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name == "list_slots":
            state = self._request("GET", "/api/state")
            return {"slots": state.get("slots", []), "approvals": state.get("approvals", [])}
        if name == "list_plugins":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            return self._request("GET", f"/api/slots/{quote(slot_id, safe='')}/plugins")
        if name == "slot_health":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            return self._request("GET", f"/api/slots/{quote(slot_id, safe='')}/health")
        if name == "run_slot_command":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id or not str(arguments.get("command", "")).strip():
                raise ValueError("slot_id and command are required")
            payload = {"command": str(arguments["command"]), "subdir": str(arguments.get("subdir", ""))}
            if "timeout_seconds" in arguments:
                payload["timeout_seconds"] = arguments["timeout_seconds"]
            return self._request("POST", f"/api/slots/{quote(slot_id, safe='')}/command", json=payload)
        if name == "start_pipeline":
            payload = {
                "requirement": str(arguments.get("requirement", "")),
                "repo_path": str(arguments.get("repo_path", "")),
                "test_command": str(arguments.get("test_command", "pytest -q")),
                "target_slots": arguments.get("target_slots") or [],
                "model": str(arguments.get("model", "")),
                "agent_backend": str(arguments.get("agent_backend", "")),
                "planner_mode": str(arguments.get("planner_mode", "")),
                "reviewer_mode": str(arguments.get("reviewer_mode", "")),
                "require_approval": bool(arguments.get("require_approval", False)),
            }
            # The HTTP API accepts agent_mode + agent_cli for compatibility.
            backend = payload.pop("agent_backend")
            if backend.startswith("cli:"):
                payload.update({"agent_mode": "cli", "agent_cli": backend.split(":", 1)[1]})
            elif backend:
                payload["agent_mode"] = backend
            return self._request("POST", "/api/pipelines", json=payload)
        if name == "get_pipeline_status":
            pipeline_id = str(arguments.get("pipeline_id", ""))
            if not pipeline_id:
                raise ValueError("pipeline_id is required")
            return self._request("GET", f"/api/pipelines/{quote(pipeline_id, safe='')}")
        if name == "list_pending_reviews":
            return self._request("GET", "/api/reviews/pending")
        if name == "post_pipeline_message":
            pipeline_id = str(arguments.get("pipeline_id", ""))
            content = str(arguments.get("content", "")).strip()
            if not pipeline_id or not content:
                raise ValueError("pipeline_id and content are required")
            payload = {key: arguments[key] for key in ("content", "sender_role", "sender_slot", "target_slot", "subtask_id") if key in arguments}
            return self._request("POST", f"/api/pipelines/{quote(pipeline_id, safe='')}/messages", json=payload)
        if name == "submit_plan":
            pipeline_id = str(arguments.get("pipeline_id", ""))
            if not pipeline_id or not isinstance(arguments.get("subtasks"), list):
                raise ValueError("pipeline_id and subtasks are required")
            return self._request("POST", f"/api/pipelines/{quote(pipeline_id, safe='')}/plan", json={"subtasks": arguments["subtasks"], "planner_slot": arguments.get("planner_slot", "mac-antigravity")})
        if name == "submit_review":
            pipeline_id, subtask_id = str(arguments.get("pipeline_id", "")), str(arguments.get("subtask_id", ""))
            if not pipeline_id or not subtask_id:
                raise ValueError("pipeline_id and subtask_id are required")
            return self._request("POST", f"/api/pipelines/{quote(pipeline_id, safe='')}/subtasks/{quote(subtask_id, safe='')}/review", json={"decision": arguments.get("decision"), "feedback": arguments.get("feedback", ""), "reviewer_slot": arguments.get("reviewer_slot", "mac-antigravity")})
        if name == "resolve_approval":
            subtask_id = str(arguments.get("subtask_id", ""))
            return self._request("POST", f"/api/approvals/{quote(subtask_id, safe='')}", json={"decision": arguments.get("decision"), "feedback": arguments.get("feedback", "")})
        if name == "sync_worker":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            return self._request("POST", f"/api/slots/{quote(slot_id, safe='')}/sync")
        if name == "get_task_status":
            task_id = str(arguments.get("task_id", ""))
            if not task_id:
                raise ValueError("task_id is required")
            return self._request("GET", f"/api/tasks/{quote(task_id, safe='')}")
        if name == "tail_slot_logs":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            path = f"/api/slots/{quote(slot_id, safe='')}/logs"
            if "limit" in arguments:
                limit = arguments["limit"]
                if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
                    raise ValueError("limit must be an integer between 1 and 500")
                path += f"?limit={limit}"
            return self._request("GET", path)
        if name == "get_task_diff":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            path = f"/api/slots/{quote(slot_id, safe='')}/pty/diff"
            if "subdir" in arguments and str(arguments.get("subdir", "")):
                path += f"?subdir={quote(str(arguments['subdir']), safe='')}"
            return self._request("GET", path)
        if name == "cancel_task":
            slot_id = str(arguments.get("slot_id", ""))
            if not slot_id:
                raise ValueError("slot_id is required")
            kwargs: dict[str, Any] = {}
            if "task_id" in arguments and str(arguments.get("task_id", "")):
                kwargs["json"] = {"task_id": str(arguments["task_id"])}
            return self._request("POST", f"/api/slots/{quote(slot_id, safe='')}/kill", **kwargs)
        if name == "list_gui_bridges":
            return self._request("GET", "/api/gui-bridges")
        if name == "submit_gui_message":
            target = arguments.get("target")
            prompt = str(arguments.get("prompt", ""))
            if not isinstance(target, dict) or not str(target.get("app_profile", "")).strip() or not prompt.strip():
                raise ValueError("target.app_profile and prompt are required")
            payload = {"target": {"app_profile": str(target["app_profile"])}, "prompt": prompt}
            for key in ("permission_mode", "requires_user_approval", "timeout_seconds", "idempotency_key", "external_session_id", "account_id", "account_group_id", "bridge_id", "chat_id", "bundle_id", "window_title"):
                if key in arguments:
                    payload[key] = arguments[key]
            return self._request("POST", "/api/gui-bridges/jobs", json=payload)
        if name == "get_gui_job_status":
            job_id = str(arguments.get("job_id", ""))
            if not job_id:
                raise ValueError("job_id is required")
            return self._request("GET", f"/api/gui-bridges/jobs/{quote(job_id, safe='')}")
        if name == "cancel_gui_job":
            job_id = str(arguments.get("job_id", ""))
            if not job_id:
                raise ValueError("job_id is required")
            reason = str(arguments.get("reason", "user_cancelled"))
            return self._request("POST", f"/api/gui-bridges/jobs/{quote(job_id, safe='')}/cancel", json={"reason": reason})
        raise ValueError(f"unknown tool: {name}")

    def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        if method == "initialize":
            return {"protocolVersion": params.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "multi-agent-workbench", "version": "1.0.0"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            value = self.call_tool(str(params.get("name", "")), dict(params.get("arguments") or {}))
            return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, indent=2)}], "structuredContent": value, "isError": False}
        raise ValueError(f"method not found: {method}")

def _is_loopback_master_url(base_url: str) -> bool:
    try:
        return (urlsplit(base_url).hostname or "").lower() in {"127.0.0.1", "localhost"}
    except ValueError:
        return False


def _ensure_local_master_started(base_url: str) -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    start_script = os.path.join(root, "start_local.py")
    python = os.path.join(root, ".venv", "bin", "python")
    if not os.path.isfile(python):
        python = sys.executable
    subprocess.Popen(
        [python, start_script],
        cwd=root,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 15.0
    health_url = base_url.rstrip("/") + "/api/health"
    while time.monotonic() < deadline:
        try:
            response = httpx.get(health_url, headers={"Authorization": f"Bearer {HUB_TOKEN}"}, timeout=1.0, trust_env=False)
            if response.status_code < 400:
                return
        except (httpx.HTTPError, OSError):
            pass
        time.sleep(0.25)
    raise RuntimeError("local Master did not become healthy within 15 seconds")


def _read_message(stream: BinaryIO) -> tuple[dict[str, Any] | None, bool]:
    first = stream.readline()
    if not first:
        raise EOFError
    if first.lower().startswith(b"content-length:"):
        headers = [first]
        while True:
            line = stream.readline()
            if not line or line in {b"\r\n", b"\n"}:
                break
            headers.append(line)
        length = next((int(line.split(b":", 1)[1].strip()) for line in headers if line.lower().startswith(b"content-length:")), 0)
        body = stream.read(length)
        return (json.loads(body.decode("utf-8")) if body else None), True
    try:
        return json.loads(first.decode("utf-8")), False
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None, False


def _write_message(stream: BinaryIO, payload: dict[str, Any], framed: bool) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    else:
        stream.write(body + b"\n")
    stream.flush()


def serve_stdio(stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
    stdin, stdout = stdin or sys.stdin.buffer, stdout or sys.stdout.buffer
    bridge = MCPBridge()
    try:
        while True:
            try:
                message, framed = _read_message(stdin)
            except EOFError:
                break
            if message is None:
                continue
            if message.get("method") == "notifications/initialized":
                continue
            request_id = message.get("id")
            response: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
            try:
                response["result"] = bridge.dispatch(str(message.get("method", "")), message.get("params") or {})
            except Exception as exc:
                response["error"] = {"code": -32603, "message": str(exc)}
            if request_id is not None:
                _write_message(stdout, response, framed)
    finally:
        bridge.close()


if __name__ == "__main__":
    serve_stdio()
