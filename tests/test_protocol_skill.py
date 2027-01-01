from pathlib import Path
import os

from fastapi.testclient import TestClient

import master.main as main


def _client(monkeypatch):
    monkeypatch.setattr(main, "HUB_TOKEN", "protocol-test-token")
    return TestClient(main.app, headers={"Authorization": "Bearer protocol-test-token"})


def test_skill_exists_and_frontmatter():
    path = main._protocol_skill_source_path()
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "name: multi-agent-planner-protocol" in text
    assert "description:" in text


def test_protocol_install_and_up_to_date(monkeypatch, tmp_path):
    source = tmp_path / "SKILL.md"
    source.write_text("---\nname: multi-agent-planner-protocol\ndescription: test\n---\n", encoding="utf-8")
    monkeypatch.setattr(main, "_protocol_skill_source_path", lambda: source)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    client = _client(monkeypatch)
    first = client.post("/api/duo/install-protocol-skill", json={"targets": ["all"]})
    assert first.status_code == 200
    assert {row["status"] for row in first.json()["results"]} == {"installed"}
    second = client.post("/api/duo/install-protocol-skill", json={"targets": "codex"})
    assert second.status_code == 200
    assert second.json()["results"][0]["status"] == "up_to_date"
    status = client.get("/api/duo/protocol-skill")
    assert status.status_code == 200 and status.json()["exists"] is True


def test_invalid_protocol_target(monkeypatch, tmp_path):
    source = tmp_path / "SKILL.md"
    source.write_text("skill", encoding="utf-8")
    monkeypatch.setattr(main, "_protocol_skill_source_path", lambda: source)
    client = _client(monkeypatch)
    response = client.post("/api/duo/install-protocol-skill", json={"targets": ["unknown"]})
    assert response.status_code == 400


def test_local_open_app_syncs_protocol_skill(monkeypatch, tmp_path):
    source = tmp_path / "SKILL.md"
    source.write_text("skill", encoding="utf-8")
    monkeypatch.setattr(main, "_protocol_skill_source_path", lambda: source)
    monkeypatch.setattr(main.sys, "platform", "darwin")

    class Process:
        async def wait(self):
            return 0

    async def fake_exec(*args):
        return Process()

    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(main, "_protocol_skill_target_map", lambda: {"codex": tmp_path / "codex" / "SKILL.md", "antigravity": tmp_path / "agy" / "SKILL.md"})
    client = _client(monkeypatch)
    response = client.post("/api/local/open-app", json={"app": "codex", "from_duo": True})
    assert response.status_code == 200
    assert response.json()["protocol_skill"]["results"][0]["status"] == "installed"
