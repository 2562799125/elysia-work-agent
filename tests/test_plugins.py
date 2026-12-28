import json

import pytest
from fastapi.testclient import TestClient

from master import main

BASE = "/api/slots/one/plugins"
MANIFEST = {"id": "sample", "name": "Sample", "version": "1", "permissions": ["files.read"]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "plugins.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    monkeypatch.setattr(main, "state", main.HubState())
    for slot in ("one", "two"):
        main.state.db.register_device("dev-" + slot, slot, {})
    with TestClient(main.app, headers={"Authorization": "Bearer admin", "X-Operator": "alice"}) as app:
        yield app


def test_plugin_lifecycle(client):
    installed = client.post(BASE + "/install", json=MANIFEST).json()["plugin"]
    assert installed["status"] == "pending_approval"
    assert installed["installed_by"] == "alice"
    assert client.get(BASE).json()["plugins"] == [installed]
    assert client.get("/api/slots/two/plugins").json()["plugins"] == []
    assert client.post("/api/slots/two/plugins/sample/enable").status_code == 404
    for action, status in [("enable", "enabled"), ("disable", "disabled")]:
        result = client.post(BASE + "/sample/" + action, headers={"X-Operator": "bob"})
        assert result.json()["plugin"]["status"] == status
        assert main.state.db.get_plugin("one", "sample")["status"] == status
    logs = client.get("/api/audit?slot_id=one").json()["logs"]
    assert [(row["event"], row["operator"]) for row in reversed(logs)] == [
        ("plugin_install", "alice"), ("plugin_list", "alice"),
        ("plugin_enable", "bob"), ("plugin_disable", "bob")]
    assert all(row["device_id"] == "dev-one" for row in logs)
    assert json.loads(logs[0]["detail"])["plugin_id"] == "sample"


@pytest.mark.parametrize("permission", ["system.service", "registry.write", "network.any", "credentials.read"])
def test_sensitive_permissions_require_approval(client, permission):
    manifest = dict(MANIFEST, permissions=["files.read", permission])
    plugin = client.post(BASE + "/install", json={"manifest": manifest, "auto_enable": True}).json()["plugin"]
    assert plugin["status"] == "pending_approval"
    assert plugin["sensitive_permissions"] == [permission]
    assert main.state.db.list_audit()[0]["risk"] == "high_risk"
    approved = client.post(BASE + "/sample/enable", headers={"If-Match": f'"{plugin["updated_at"]}"'})
    assert approved.json()["plugin"]["status"] == "enabled"


def test_upgrade_and_rollback(client):
    original = dict(MANIFEST, extra={"setting": 1})
    first = client.post(BASE + "/install", json=dict(original, auto_enable=True)).json()["plugin"]
    assert first["status"] == "enabled"
    assert client.post(BASE + "/sample/rollback").status_code == 400
    update = dict(MANIFEST, name="New", version="2", permissions=["network.any"])
    for _ in range(2):
        new = client.post(BASE + "/install", json=update).json()["plugin"]
        assert new["previous_version"] == "1"
        assert new["status"] == "pending_approval"
    stale = client.post(BASE + "/sample/enable", headers={"If-Match": f'"{first["updated_at"]}"'})
    assert stale.status_code == 412
    restored = client.post(BASE + "/sample/rollback", headers={"X-Operator": "reviewer"}).json()["plugin"]
    assert restored["manifest"] == original
    assert restored["status"] == "rolled_back"
    assert restored["previous_version"] is None
    assert restored["sensitive_permissions"] == []
    for key in ("name", "version", "permissions"):
        assert restored[key] == original[key]
    log = main.state.db.list_audit()[0]
    assert (log["event"], log["operator"]) == ("plugin_rollback", "reviewer")
    assert client.post(BASE + "/sample/rollback").status_code == 400


@pytest.mark.parametrize("invalid", [
    {"id": "../bad"}, {"name": " "}, {"version": 2}, {"permissions": "network.any"},
    {"permissions": [None]}, {"permissions": [" network.any"]}, {"auto_enable": "false"},
])
def test_invalid_install(client, invalid):
    assert client.post(BASE + "/install", json={**MANIFEST, **invalid}).status_code == 400
    assert main.state.db.list_plugins("one") == []


def test_access_and_missing_records(client):
    assert client.get(BASE, headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.post("/api/slots/missing/plugins/install", json=MANIFEST).status_code == 404
    for action in ("enable", "disable", "rollback"):
        assert client.post(BASE + "/missing/" + action).status_code == 404
    main.state.db.change_device("dev-one", "disabled")
    assert client.post(BASE + "/install", json=MANIFEST).status_code == 409


def test_explicit_approval_and_encoded_operator(client):
    client.post(BASE + "/install", json=dict(MANIFEST, auto_enable=False))
    assert main.state.db.get_plugin("one", "sample")["status"] == "pending_approval"
    headers = {"X-Operator": "%E5%AE%A1%E6%A0%B8%E5%91%98", "X-Operator-Encoding": "percent"}
    assert client.post(BASE + "/sample/enable", headers=headers).is_success
    assert main.state.db.list_audit()[0]["operator"] == "审核员"
