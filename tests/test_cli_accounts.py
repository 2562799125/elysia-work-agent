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
