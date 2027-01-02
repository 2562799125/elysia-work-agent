from __future__ import annotations

import pathlib
import tempfile

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from master import main
from master.mcp_server import MCPBridge


@pytest.fixture()
def client(monkeypatch):
    db_path = pathlib.Path(tempfile.mkdtemp()) / "gui-bridge.sqlite"
    monkeypatch.setattr(main, "DB_PATH", str(db_path))
    monkeypatch.setattr(main, "HUB_TOKEN", "test-token")
    monkeypatch.setattr(main, "is_loopback_host", lambda host: True)
    monkeypatch.setattr(main, "state", main.HubState())
    with TestClient(main.app) as test_client:
        yield test_client, main.state


def register(ws, bridge_id="bridge-1", profiles=("antigravity",), modes=("auto",)):
    ws.send_json({
        "type": "register", "protocol_version": "1.0", "message_id": "m1", "sent_at": 1,
        "payload": {"bridge_id": bridge_id, "host_name": "test-host", "platform": "macos",
                    "capabilities": ["send_prompt", "read_reply", "cancel_job"],
                    "app_profiles": list(profiles), "approval_modes": list(modes)},
    })
    return ws.receive_json()


def headers():
    return {"Authorization": "Bearer test-token"}


def test_non_loopback_and_bad_token_are_rejected(monkeypatch, client):
    test_client, _ = client
    monkeypatch.setattr(main, "is_loopback_host", lambda host: False)
    with pytest.raises(WebSocketDisconnect) as exc:
        with test_client.websocket_connect("/ws/gui-bridge?token=test-token"):
            pass
    assert exc.value.code == 4403
    monkeypatch.setattr(main, "is_loopback_host", lambda host: True)
    with pytest.raises(WebSocketDisconnect) as exc:
        with test_client.websocket_connect("/ws/gui-bridge?token=wrong"):
            pass
    assert exc.value.code == 4401


def test_register_heartbeat_and_disconnect_cleanup(client):
    test_client, state = client
    with test_client.websocket_connect("/ws/gui-bridge?token=test-token") as ws:
        assert register(ws)["type"] == "registered"
        ws.send_json({"type": "heartbeat", "payload": {"bridge_id": "bridge-1"}})
        assert ws.receive_json()["type"] == "heartbeat_ack"
        assert state.db.get_gui_bridge("bridge-1")["status"] == "online"
    assert state.db.get_gui_bridge("bridge-1")["status"] == "offline"


def test_mcp_four_tools_use_master_http_api(client, monkeypatch):
    _, _ = client
    bridge = MCPBridge(base_url="http://127.0.0.1:8000", token="test-token")
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"ok": True, "path": path}

    monkeypatch.setattr(bridge, "_request", fake_request)
    assert bridge.call_tool("list_gui_bridges", {})["ok"]
    assert bridge.call_tool("submit_gui_message", {"target": {"app_profile": "antigravity"}, "prompt": "hello"})["ok"]
    assert bridge.call_tool("get_gui_job_status", {"job_id": "j1"})["ok"]
    assert bridge.call_tool("cancel_gui_job", {"job_id": "j1"})["ok"]
    assert [item[:2] for item in calls] == [
        ("GET", "/api/gui-bridges"), ("POST", "/api/gui-bridges/jobs"),
        ("GET", "/api/gui-bridges/jobs/j1"), ("POST", "/api/gui-bridges/jobs/j1/cancel"),
    ]
    bridge.close()


def test_turbo_unsupported_and_no_online_bridge(client):
    test_client, _ = client
    response = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "x", "permission_mode": "turbo"})
    assert response.status_code == 400
    with test_client.websocket_connect("/ws/gui-bridge?token=test-token") as ws:
        register(ws, profiles=("chatgpt",))
        response = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "x"})
        assert response.status_code == 400
        assert response.json()["detail"]["error_code"] == "unsupported"


def test_duplicate_idempotency_and_account_group_mutual_exclusion(client):
    test_client, state = client
    account = state.db.create_cli_account("agy", "shared", account_id="a1", account_group_id="group-1", shares_gui_account=True)
    state.active_cli_locks["a1"] = {"account_id": "a1", "account_group_id": "group-1"}
    with test_client.websocket_connect("/ws/gui-bridge?token=test-token") as ws:
        register(ws)
        busy = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "x", "account_id": "a1", "account_group_id": "group-1"})
        assert busy.status_code == 409
        assert busy.json()["detail"]["error_code"] == "account_busy"
        state.active_cli_locks.clear()
        first = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "x", "permission_mode": "auto", "idempotency_key": "same"})
        assert first.status_code == 200
        ws.receive_json()
        second = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "x", "permission_mode": "auto", "idempotency_key": "same"})
        assert second.status_code == 200
        assert second.json()["duplicate"] is True
    state.active_gui_locks["job-lock"] = {"account_id": "a1", "account_group_id": "group-1", "expires_at": 10**20}
    allowed, _ = main._check_cli_account_lock("agy", account)
    assert allowed is False


def test_job_result_external_session_chat_writeback_and_normalization(client):
    test_client, state = client
    chat = state.db.create_master_chat("antigravity", chat_id="chat-1")
    state.db.update_master_chat_session("chat-1", "external-1")
    with test_client.websocket_connect("/ws/gui-bridge?token=test-token") as ws:
        register(ws)
        response = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "secret prompt", "permission_mode": "auto", "external_session_id": "external-1", "idempotency_key": "result-1"})
        job_id = response.json()["job"]["job_id"]
        ws.receive_json()
        ws.send_json({"type": "job_result", "payload": {"job_id": job_id, "status": "succeeded", "reply": "answer"}})
        assert ws.receive_json()["type"] == "job_result_ack"
        job = state.db.get_gui_job(job_id)
        assert job["status"] == "succeeded"
        assert any(item["content"] == "answer" and item["role"] == "assistant" for item in state.db.get_master_chat("chat-1")["messages"])
        ws.send_json({"type": "job_result", "payload": {"job_id": job_id, "status": "unsupported", "error_code": "unsupported"}})
        assert state.db.get_gui_job(job_id)["status"] == "succeeded"


def test_empty_reply_manual_copy_and_audit_privacy(client):
    test_client, state = client
    with test_client.websocket_connect("/ws/gui-bridge?token=test-token") as ws:
        register(ws)
        response = test_client.post("/api/gui-bridges/jobs", headers=headers(), json={"target": {"app_profile": "antigravity"}, "prompt": "API_KEY=secret-token", "permission_mode": "auto", "idempotency_key": "empty-1"})
        job_id = response.json()["job"]["job_id"]
        ws.receive_json()
        ws.send_json({"type": "job_result", "payload": {"job_id": job_id, "status": "succeeded", "reply": ""}})
        assert ws.receive_json()["type"] == "job_result_ack"
        job = state.db.get_gui_job(job_id)
        assert job["status"] == "failed"
        assert job["error_code"] == "reply_not_detected"
        ws.send_json({"type": "job_result", "payload": {"job_id": job_id, "status": "manual_copy_required", "error_code": "manual_copy_required"}})
        audits = state.db.list_audit(task_id=job_id, limit=20)
        serialized = str(audits)
        assert "secret-token" not in serialized
        assert "API_KEY=secret-token" not in serialized

