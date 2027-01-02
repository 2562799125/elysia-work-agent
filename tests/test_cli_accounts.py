import os
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from master import main


def _client(tmp_path: Path) -> TestClient:
    os.environ["HUB_TOKEN"] = "test-token-cli-accounts"
    main.HUB_TOKEN = "test-token-cli-accounts"
    main.state = main.HubState()
    return TestClient(main.app)


def test_cli_accounts_crud_and_activation(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer test-token-cli-accounts"}

    r = client.get("/api/cli-accounts", headers=headers)
    assert r.status_code == 200
    accounts = r.json()["accounts"]
    assert len(accounts) >= 2
    assert any(a["platform"] == "agy" and a["is_active"] for a in accounts)

    # Create isolated second agy account
    created = client.post(
        "/api/cli-accounts",
        headers=headers,
        json={
            "platform": "agy",
            "label": "Antigravity 备用号",
            "isolated": True,
            "shares_gui_account": False,
        },
    )
    assert created.status_code == 200
    acc = created.json()["account"]
    assert acc["platform"] == "agy"
    assert acc["shares_gui_account"] is False
    assert Path(acc["profile_dir"]).is_dir()

    # Activate the new account
    act = client.post(f"/api/cli-accounts/{acc['id']}/activate", headers=headers)
    assert act.status_code == 200
    assert act.json()["account"]["is_active"] is True

    # Delete it and verify default falls back to active
    deleted = client.delete(f"/api/cli-accounts/{acc['id']}", headers=headers)
    assert deleted.status_code == 200
    after = client.get("/api/cli-accounts?platform=agy", headers=headers).json()["accounts"]
    assert len(after) == 1
    assert after[0]["is_active"] is True


def test_cli_accounts_discover(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "discover.db")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(main.shutil, "which", lambda name: name if name in {"codex", "agy"} else None)
    monkeypatch.setattr(main, "_gui_app_installed", lambda app_name: app_name == "Antigravity")
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer test-token-cli-accounts"}

    first = client.post("/api/cli-accounts/discover", headers=headers)
    assert first.status_code == 200
    body = first.json()
    assert {(row["platform"], row["endpoint_kind"]) for row in body["added"]} == {("agy", "gui")}
    assert {row["platform"] for row in body["accounts"]} <= {"agy", "codex"}
    assert not any(row["platform"] in {"gemini", "claude", "codebuddy"} for row in body["accounts"])
    assert sum(1 for row in body["accounts"] if row["platform"] == "agy" and row["endpoint_kind"] == "gui") == 1

    second = client.post("/api/cli-accounts/discover", headers=headers)
    assert second.status_code == 200
    assert second.json()["added"] == []
    assert len(second.json()["accounts"]) == len(body["accounts"])


def test_cli_account_endpoint_fields_and_terminal_mutex(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "endpoint.db")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer test-token-cli-accounts"}
    gui = client.post("/api/cli-accounts", headers=headers, json={
        "platform": "codex", "label": "GUI official", "endpoint_kind": "gui", "account_source": "official",
    })
    assert gui.status_code == 200
    assert gui.json()["account"]["endpoint_kind"] == "gui"
    relay = client.post("/api/cli-accounts", headers=headers, json={
        "platform": "codex", "label": "CLI relay", "endpoint_kind": "cli", "account_source": "relay",
        "relay_url": "https://relay.example.com", "shares_gui_account": True,
    })
    assert relay.status_code == 200
    relay_account = relay.json()["account"]
    assert relay_account["account_source"] == "relay"
    assert relay_account["relay_url"] == "https://relay.example.com"
    updated = client.put(f"/api/cli-accounts/{relay_account['id']}", headers=headers, json={"endpoint_kind": "gui", "account_source": "official", "relay_url": ""})
    assert updated.status_code == 200
    assert updated.json()["account"]["endpoint_kind"] == "gui"
    assert client.post("/api/cli-accounts", headers=headers, json={"platform": "codex", "label": "bad", "endpoint_kind": "web"}).status_code == 400
    assert client.put(f"/api/cli-accounts/{relay_account['id']}", headers=headers, json={"account_source": "bad"}).status_code == 400
    with patch.object(main, "_is_gui_app_running", return_value=True), patch.object(main.sys, "platform", "darwin"):
        blocked = client.post(f"/api/cli-accounts/{relay_account['id']}/launch-terminal", headers=headers)
    assert blocked.status_code == 409


def test_cli_gui_mutex_blocks_when_same_account(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "mutex.db")
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer test-token-cli-accounts"}

    # Active agy account has shares_gui_account=True by default
    agy_acc = main.state.db.get_active_cli_account("agy")
    assert agy_acc is not None and agy_acc["shares_gui_account"] is True

    with patch.object(main, "_is_gui_app_running", return_value=True):
        allowed, reason = main._check_cli_account_lock("agy", agy_acc)
        assert allowed is False
        assert "Antigravity" in reason
        assert "互斥" in reason

        # Isolated account without shares_gui_account is allowed
        iso = main.state.db.create_cli_account("agy", "备用隔离号", profile_dir=str(tmp_path / "p2"), shares_gui_account=False)
        allowed_iso, _ = main._check_cli_account_lock("agy", iso)
        assert allowed_iso is True

    # Reverse direction: when CLI lock is active, opening Antigravity GUI returns 409
    lock_id = main._acquire_cli_lock(agy_acc, "agy", "chat-1")
    try:
        resp = client.post("/api/local/open-app", headers=headers, json={"app": "antigravity"})
        assert resp.status_code == 409
        assert "同账号 CLI" in resp.json()["detail"]
    finally:
        main._release_cli_lock(lock_id)


def test_sanitized_child_env_and_stale_task_cleanup(tmp_path, monkeypatch):
    from worker.agent_runner import sanitized_child_env

    env = sanitized_child_env({
        "PATH": "/usr/bin",
        "HUB_TOKEN": "secret-hub",
        "DEVICE_TOKEN": "secret-dev",
        "CODEX_MAC_TOKEN": "secret-mcp",
        "API_KEYS": "sk-1,sk-2",
        "OPENAI_API_KEY": "keep-cli-key",
    })
    assert env["PATH"] == "/usr/bin"
    assert env["OPENAI_API_KEY"] == "keep-cli-key"
    for leaked in ("HUB_TOKEN", "DEVICE_TOKEN", "CODEX_MAC_TOKEN", "API_KEYS"):
        assert leaked not in env

    monkeypatch.setattr(main, "DB_PATH", tmp_path / "stale.db")
    db = main.Database(tmp_path / "stale.db")
    tid = db.create_task("mac-codex", "echo hi", status="running")
    db.mark_stale_tasks_interrupted()
    row = db.get_task(tid)
    assert row is not None and row["status"] == "interrupted"


def test_start_local_rejects_weak_token_on_non_loopback(tmp_path, monkeypatch):
    import start_local

    monkeypatch.setattr(start_local, "ROOT", tmp_path)
    monkeypatch.setattr(start_local, "MASTER_DIR", tmp_path / "master")
    monkeypatch.setenv("HUB_TOKEN", "change-me")
    monkeypatch.setenv("HOST", "0.0.0.0")
    assert start_local.main() == 2
