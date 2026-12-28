import asyncio
import hashlib
import sqlite3
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from master import main
from worker.worker import WorkerClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    monkeypatch.setattr(main, "state", main.HubState())
    with TestClient(main.app, headers={"Authorization": "Bearer admin"}) as app:
        yield app


@contextmanager
def worker(client, token="admin", device="dev", slot="slot"):
    with client.websocket_connect("/ws/worker", headers={"Authorization": f"Bearer {token}"}) as ws:
        ws.send_json({"type": "register", "slot_id": slot, "device_id": device,
                      "worker_version": "2", "host_name": "host",
                      "capabilities": ["command"], "plugin_versions": {"plugin": "1"}})
        assert ws.receive_json()["type"] == "registered"
        yield ws


def denied(client, *args):
    with pytest.raises(WebSocketDisconnect) as exc, worker(client, *args):
        pytest.fail("unauthorized registration")
    assert exc.value.code in {4401, 4403}


def test_device_credentials(client):
    with worker(client) as ws:
        device = client.get("/api/devices/dev").json()["device"]
        assert client.get("/api/devices").json()["devices"] == [device]
        assert device["plugin_versions"] == {"plugin": "1"}
        assert device["capabilities"] == ["command"]
        assert device["worker_version"] == "2"
        assert client.post("/api/devices/dev/restart-worker").is_success
        assert ws.receive_json()["type"] == "restart_worker"
        token = client.post("/api/devices/dev/token").json()["token"]
    with sqlite3.connect(main.DB_PATH) as conn:
        assert conn.execute("SELECT token_hash FROM devices").fetchone()[0] == hashlib.sha256(token.encode()).hexdigest()
        assert token not in "".join(conn.iterdump())
    for path in ["/api/devices", "/api/devices/dev", "/api/audit"]:
        response = client.get(path)
        assert token not in response.text and "token_hash" not in response.text
        assert client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 401
    denied(client, token, "other", "other")
    denied(client, token, "dev", "other")
    with worker(client, token) as ws:
        assert client.post("/api/devices/dev/disable").json()["device"]["status"] == "disabled"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    denied(client, token)
    denied(client, "admin")
    denied(client, "admin", "other", "slot")
    assert client.post("/api/devices/dev/approve").json()["device"]["status"] == "active"
    with worker(client, token):
        new = client.post("/api/devices/dev/token").json()["token"]
    denied(client, token)
    with worker(client, new):
        assert client.post("/api/devices/dev/revoke").json()["device"]["status"] == "revoked"
    denied(client, new)
    denied(client, "admin")
    client.post("/api/devices/dev/approve")
    denied(client, new)
    events = {row["event"] for row in client.get("/api/audit").json()["logs"]}
    assert {"device_revoked", "restart_worker", "device_disabled", "device_token_issued"} <= events


def heartbeat(ws):
    ws.send_json({"type": "heartbeat"})
    assert ws.receive_json()["type"] == "heartbeat_ack"


def test_command_approval_and_audit(client):
    with worker(client) as ws:
        payload = {"command": "Git  PUSH origin main", "subdir": "repo"}
        response = client.post("/api/slots/slot/command", json=payload)
        assert response.status_code == 202
        item = response.json()
        assert item["status"] == "pending_approval"
        sid = item["approval_id"]
        assert client.get("/api/approvals").json()["approvals"][0]["subtask_id"] == sid
        heartbeat(ws)
        url = f"/api/approvals/{sid}"
        assert client.post(url, json={"decision": "approve", "command": "other"}).is_success
        assert ws.receive_json() == {"type": "run_task", "kind": "command", "task_id": sid, **payload}
        ws.send_json({"type": "task_done", "task_id": sid, "status": "succeeded", "exit_code": 0})
        heartbeat(ws)
        assert client.post(url, json={"decision": "approve"}).is_error
        heartbeat(ws)
        assert client.get("/api/approvals").json()["approvals"] == []
        params = {"device_id": "dev", "slot_id": "slot", "task_id": sid}
        logs = client.get("/api/audit", params=params).json()["logs"]
        assert [row["event"] for row in logs] == ["command_dispatch", "command_approved", "approval_requested"]
        assert client.get("/api/audit", params={**params, "limit": 1}).json()["logs"] == logs[:1]
        for key in params:
            assert client.get("/api/audit", params={**params, key: "missing"}).json()["logs"] == []


def test_rejection_and_legacy_worker(client):
    with client.websocket_connect("/ws/worker") as ws:
        ws.send_json({"type": "register", "slot_id": "legacy"})
        assert ws.receive_json()["type"] == "registered"
        pending = client.post("/api/tasks", json={"slot_id": "legacy", "command": "rm x"})
        assert pending.status_code == 202
        sid = pending.json()["subtask_id"]
        assert client.post(f"/api/approvals/{sid}", json={"decision": "reject"}).is_success
        heartbeat(ws)
        assert client.post("/api/slots/legacy/command", json={"command": "git status"}).status_code == 200
        assert ws.receive_json()["command"] == "git status"


@pytest.mark.parametrize("cmd", [
    " RM -rf x", "dEl /q x", "rmdir dir", "reg.exe add X", "Sc stop svc", "SCHTASKS /create",
    "sudo systemctl stop x", "git  push", "python -m pip3 Install x", "npm\tINSTALL x",
    "winget install x", "echo ok && shutdown /s", "Restart-Computer", "git -C repo push",
])
def test_high_risk(cmd):
    assert main.classify_command_risk(cmd) == "high_risk"


def test_worker_metadata_and_risk(tmp_path, monkeypatch):
    assert main.classify_command_risk("git status") == "read_only"
    assert main.classify_command_risk("pytest -q") == "normal"
    monkeypatch.setenv("DEVICE_TOKEN", "device-secret")
    worker_client = WorkerClient(slot_id="slot", device_id="dev", workspace=tmp_path)
    assert worker_client.token == worker_client.agent_runner.token == "device-secret"
    metadata = worker_client.registration()
    assert metadata["device_id"] == "dev" and metadata["worker_version"]
    assert "restart_worker" in metadata["capabilities"]
    assert isinstance(metadata["plugin_versions"], dict)
    called = []
    monkeypatch.setattr(worker_client, "restart", lambda: called.append(True))
    asyncio.run(worker_client.handle({"type": "restart_worker"}))
    assert called == [True]


def test_provision_and_cancel(client):
    token = client.post("/api/devices/dev/token", json={"slot_id": "slot"}).json()["token"]
    assert client.post("/api/devices/another/token", json={"slot_id": "slot"}).status_code == 409
    with worker(client, token):
        response = client.post("/api/slots/slot/command", json={"command": "npm install"})
        sid = response.json()["approval_id"]
        client.post("/api/devices/dev/disable")
    client.post("/api/devices/dev/approve")
    with worker(client, token) as ws:
        assert client.post(f"/api/approvals/{sid}", json={"decision": "approve"}).is_error
        heartbeat(ws)


def test_concurrent_approval(client):
    from concurrent.futures import ThreadPoolExecutor

    with worker(client) as ws:
        response = client.post("/api/slots/slot/command", json={"command": "shutdown /s"})
        sid = response.json()["approval_id"]

        def approve():
            return client.post(f"/api/approvals/{sid}", json={"decision": "approve"}).is_success

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [executor.submit(approve) for _ in range(2)]
            assert sum(f.result() for f in results) == 1
        assert ws.receive_json()["task_id"] == sid
        heartbeat(ws)
