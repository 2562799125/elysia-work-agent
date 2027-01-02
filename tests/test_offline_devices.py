from master import main


def test_snapshot_includes_real_sleeping_devices(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "offline.db"))
    state = main.HubState()
    state.db.register_device("device-win", "win-coder-1", {
        "host_name": "YL", "worker_version": "2.05", "capabilities": ["command"],
        "plugin_versions": {},
    })
    state.db.register_device("device-local", "local-coder-1", {
        "host_name": "local", "worker_version": "2.05", "capabilities": [],
        "plugin_versions": {},
    })
    state.db.register_device("device-mac", "mac-codex-2", {
        "host_name": "mac", "worker_version": "2.05", "capabilities": [],
        "plugin_versions": {},
    })

    slots = {slot["slot_id"]: slot for slot in state.snapshot()["slots"]}
    assert slots["win-coder-1"]["status"] == "offline"
    assert slots["win-coder-1"]["display_name"] == "win-yl-codex-gui"
    assert slots["win-coder-1"]["agent_backend"] == ""
    assert slots["win-coder-1"]["default_backend"] == ""
    assert slots["win-coder-1"]["agent_backend"] != "api"
    assert slots["win-coder-1"]["default_backend"] != "api"
    assert "local-coder-1" not in slots
    assert "mac-codex-2" not in slots


def test_canonical_slot_display_name():
    assert main._canonical_slot_display_name("mac-codex", "", "mcp:codex-mac") == "mac-codex-cli"
    assert main._canonical_slot_display_name("mac-codex", "", "cli:codex") == "mac-codex-cli"
    assert main._canonical_slot_display_name("mac-antigravity", "", "cli:agy") == "mac-antigravity-cli"
    assert main._canonical_slot_display_name("win-coder-2", "CDJZWANGBO48", "mcp:codex-pc") == "win-cdj-codex-gui"
    assert main._canonical_slot_display_name("mac-codex", "", "cli:codex", pinned_display_name="我的 Codex") == "我的 Codex"
