"""Offline tests for the stdio MCP bridge."""
import io
import json
import unittest
from unittest.mock import patch

from master import mcp_server


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path == "/api/state":
            return FakeResponse({"slots": [{"slot_id": "mac-1"}], "approvals": []})
        if path == "/api/reviews/pending":
            return FakeResponse({"count": 0, "reviews": []})
        if path.startswith("/api/slots/"):
            return FakeResponse({"task_id": "t-1", "status": "running"})
        if path.startswith("/api/tasks/"):
            return FakeResponse({"task_id": "t-1", "status": "running"})
        if path == "/api/pipelines":
            return FakeResponse({"pipeline_id": "p-1", "status": "planning"})
        if path.startswith("/api/pipelines/"):
            return FakeResponse({"pipeline_id": "p-1", "subtasks": []})
        if path.startswith("/api/approvals/"):
            return FakeResponse({"approval": {"status": "approve"}})
        return FakeResponse({}, 404)

    def close(self):
        pass


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.patch = patch("master.mcp_server.httpx.Client", return_value=self.client)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.bridge = mcp_server.MCPBridge("http://master", "token")
        self.addCleanup(self.bridge.close)

    def test_initialize_tools_and_tool_calls(self):
        self.assertIn("serverInfo", self.bridge.dispatch("initialize", {}))
        tools = self.bridge.dispatch("tools/list", {})["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {
            "list_slots", "list_plugins", "slot_health", "run_slot_command", "start_pipeline", "get_pipeline_status", "list_pending_reviews", "post_pipeline_message", "submit_plan", "submit_review", "resolve_approval", "sync_worker", "get_task_status", "tail_slot_logs", "get_task_diff", "cancel_task",
            "list_gui_bridges", "submit_gui_message", "get_gui_job_status", "cancel_gui_job",
        })
        self.assertEqual(self.bridge.call_tool("list_slots", {})["slots"][0]["slot_id"], "mac-1")
        self.bridge.call_tool("run_slot_command", {"slot_id": "mac/1", "command": "pytest", "subdir": "src"})
        self.bridge.call_tool("start_pipeline", {"requirement": "add tests", "repo_path": ".", "agent_backend": "cli:codex"})
        self.bridge.call_tool("get_pipeline_status", {"pipeline_id": "p/1"})
        self.bridge.call_tool("list_pending_reviews", {})
        self.bridge.call_tool("post_pipeline_message", {"pipeline_id": "p/1", "content": "hello"})
        self.bridge.call_tool("submit_plan", {"pipeline_id": "p/1", "subtasks": [{"title": "x"}]})
        self.bridge.call_tool("submit_review", {"pipeline_id": "p/1", "subtask_id": "s/1", "decision": "PASS"})
        self.bridge.call_tool("resolve_approval", {"subtask_id": "s/1", "decision": "approve", "feedback": "ok"})
        self.bridge.call_tool("get_task_status", {"task_id": "t/1"})
        self.bridge.call_tool("tail_slot_logs", {"slot_id": "mac/1", "limit": 25})
        self.bridge.call_tool("get_task_diff", {"slot_id": "mac/1", "subdir": "src/lib"})
        self.bridge.call_tool("cancel_task", {"slot_id": "mac/1", "task_id": "t/1"})
        paths = [call[1] for call in self.client.calls]
        self.assertIn("/api/slots/mac%2F1/command", paths)
        self.assertIn("/api/pipelines/p%2F1", paths)
        self.assertIn("/api/reviews/pending", paths)
        self.assertIn("/api/approvals/s%2F1", paths)
        self.assertIn("/api/tasks/t%2F1", paths)
        self.assertIn("/api/slots/mac%2F1/logs?limit=25", paths)
        self.assertIn("/api/slots/mac%2F1/pty/diff?subdir=src%2Flib", paths)
        kill_call = next(call for call in self.client.calls if call[1] == "/api/slots/mac%2F1/kill")
        self.assertEqual(kill_call[2]["json"], {"task_id": "t/1"})
        pipeline_call = next(call for call in self.client.calls if call[1] == "/api/pipelines")
        self.assertEqual(pipeline_call[2]["json"]["agent_mode"], "cli")
        self.assertEqual(pipeline_call[2]["json"]["agent_cli"], "codex")

    def test_content_length_stdio_framing(self):
        request = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode()
        stream = io.BytesIO(f"Content-Length: {len(request)}\r\n\r\n".encode() + request)
        output = io.BytesIO()
        with patch.object(mcp_server, "MCPBridge", return_value=self.bridge):
            mcp_server.serve_stdio(stream, output)
        raw = output.getvalue()
        header, body = raw.split(b"\r\n\r\n", 1)
        self.assertTrue(header.startswith(b"Content-Length: "))
        self.assertEqual(int(header.split(b":", 1)[1]), len(body))
        self.assertEqual(json.loads(body)["result"], {})

    def test_unknown_tool_returns_json_rpc_error(self):
        with self.assertRaises(ValueError):
            self.bridge.call_tool("missing", {})

    def test_local_master_autostart_only_for_loopback(self):
        error = mcp_server.httpx.ConnectError("offline")
        local = mcp_server.MCPBridge("http://127.0.0.1:8000", "token")
        local.client.request = unittest.mock.Mock(side_effect=[error, FakeResponse({"ok": True})])
        with patch.object(mcp_server, "_ensure_local_master_started") as ensure:
            self.assertEqual(local._request("GET", "/api/health"), {"ok": True})
            ensure.assert_called_once_with("http://127.0.0.1:8000")
        local.close()

        remote = mcp_server.MCPBridge("https://master.example.com", "token")
        remote.client.request = unittest.mock.Mock(side_effect=error)
        with patch.object(mcp_server, "_ensure_local_master_started") as ensure_remote:
            with self.assertRaises(mcp_server.httpx.ConnectError):
                remote._request("GET", "/api/health")
            ensure_remote.assert_not_called()
        remote.close()
