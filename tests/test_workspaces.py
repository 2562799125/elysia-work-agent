"""Persistent local workspaces, native picker and per-chat bindings."""
import asyncio
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from master import main
from master.db import Database


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "workspace-admin")
    monkeypatch.setattr(main, "state", main.HubState())
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("LOCAL_WORKSPACE", str(root))
    with TestClient(main.app, headers={"Authorization": "Bearer workspace-admin"}) as app:
        yield app


def test_local_workspaces_crud_and_chat_migration(tmp_path):
    db_path = tmp_path / "old.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("""CREATE TABLE master_chats (
            chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, brain TEXT NOT NULL,
            external_session_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
            updated_at REAL NOT NULL)""")
        conn.execute("INSERT INTO master_chats VALUES ('old', 'Old chat', 'codex', '', 1, 1)")
    db = Database(db_path)
    with sqlite3.connect(db_path) as conn:
        assert "workspace_path" in {row[1] for row in conn.execute("PRAGMA table_info(master_chats)")}
    assert db.get_master_chat("old")["workspace_path"] == ""
    first = db.add_local_workspace(str(tmp_path / "one"))
    second = db.add_local_workspace(str(tmp_path / "two"), "Two")
    assert first["name"] == "one"
    updated = db.add_local_workspace(first["path"], "Renamed")
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["last_used_at"] >= first["last_used_at"]
    assert [w["id"] for w in db.list_local_workspaces()] == [first["id"], second["id"]]
    assert db.get_local_workspace(first["id"])["name"] == "Renamed"
    assert db.is_local_workspace(first["path"])
    assert not db.is_local_workspace(first["path"] + "/")
    msg = db.add_master_chat_message("old", "user", "hello")
    chat = db.update_master_chat_workspace("old", first["path"])
    assert chat["workspace_path"] == first["path"] and chat["messages"][0]["id"] == msg["id"]
    assert db.update_master_chat_workspace("missing", "") is None
    assert db.create_master_chat("codex", workspace_path=first["path"])["workspace_path"] == first["path"]
    assert Database(db_path).get_master_chat("old")["workspace_path"] == first["path"]
    assert db.delete_local_workspace(first["id"])
    assert not db.delete_local_workspace(first["id"])
    assert db.get_local_workspace(first["id"]) is None
    assert not db.is_local_workspace(first["path"])


def test_resolve_chat_cwd_whitelist_and_traversal(client, tmp_path, monkeypatch):
    root = tmp_path / "root"
    child = root / "project"
    child.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    for raw in ("/etc", "../escape", str(outside), "/"):
        with pytest.raises(HTTPException) as error:
            main._resolve_chat_cwd(raw)
        assert error.value.status_code == 400
    assert main._resolve_chat_cwd(None) == str(root)
    assert main._resolve_chat_cwd("project") == str(child)
    assert main._resolve_chat_cwd(str(child)) == str(child)
    with pytest.raises(HTTPException) as error:
        main._resolve_chat_cwd("missing")
    assert error.value.status_code == 404
    main.state.db.add_local_workspace(str(outside))
    assert main._resolve_chat_cwd(str(outside)) == str(outside)
    link = root / "escape-link"
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(HTTPException):
        main._resolve_chat_cwd("escape-link")
    assert main._is_allowed_workspace_path(str(link)) is None


def test_workspaces_api_and_pick_folder(client, tmp_path, monkeypatch):
    folder = tmp_path / "imported"
    folder.mkdir()
    (folder / ".git").mkdir()
    for raw in ("/", str(tmp_path / "missing"), ""):
        assert client.post("/api/workspaces", json={"path": raw}).status_code == 400
    response = client.post("/api/workspaces", json={"path": str(folder / ".." / "imported"), "name": "Project"})
    assert response.status_code == 200
    row = response.json()["workspace"]
    assert row["path"] == str(folder)
    assert client.get("/api/workspaces").json()["workspaces"] == [{**row, "exists": True, "is_git": True}]
    assert client.delete('/api/workspaces/' + row['id']).json() == {"ok": True, "id": row["id"]}
    assert client.delete('/api/workspaces/' + row['id']).status_code == 404
    monkeypatch.setattr(main.sys, "platform", "linux")
    assert client.post("/api/local/pick-folder").status_code == 501
    monkeypatch.setattr(main.sys, "platform", "darwin")
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(main.subprocess, "run", run)
    assert client.post("/api/local/pick-folder").json() == {"cancelled": True}
    assert calls[0][0] == ["osascript", "-e", 'POSIX path of (choose folder with prompt "选择要引入的工作区文件夹")']
    assert calls[0][1] == dict(capture_output=True, text=True, timeout=120, check=False, shell=False)
    monkeypatch.setattr(main.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=str(folder) + "/\n"))
    picked = client.post("/api/local/pick-folder").json()
    assert picked["cancelled"] is False
    assert picked["workspace"]["exists"] and picked["workspace"]["is_git"]
    assert main.state.db.is_local_workspace(str(folder))
    assert client.get("/api/workspaces").json()["workspaces"][0]["id"] == picked["workspace"]["id"]
    events = {r["event"] for r in main.state.db.list_audit()}
    assert {"workspace_added", "workspace_deleted"} <= events
    monkeypatch.setattr(main.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="/\n"))
    assert client.post("/api/local/pick-folder").status_code == 400


def test_chat_workspace_binding_and_fallback_cwd(client, tmp_path, monkeypatch):
    folder = tmp_path / "bound"
    folder.mkdir()
    relative_folder = Path(main.os.environ["LOCAL_WORKSPACE"]) / "微信小程序"
    relative_folder.mkdir()
    chat = client.post("/api/chats", json={"brain": "codex"}).json()["chat"]
    url = '/api/chats/' + chat['chat_id']
    assert client.patch(url, json={}).status_code == 400
    assert client.patch(url, json={"workspace_path": str(folder)}).status_code == 400
    relative_patch = client.patch(url, json={"workspace_path": "微信小程序"})
    assert relative_patch.status_code == 200
    assert relative_patch.json()["chat"]["workspace_path"] == str(relative_folder)
    assert client.patch(url, json={"workspace_path": "../escape"}).status_code == 400
    assert client.post("/api/chats", json={"brain": "codex", "workspace_path": str(folder)}).status_code == 400
    main.state.db.add_local_workspace(str(folder))
    assert client.patch(url, json={"workspace_path": str(folder), "title": "Bound"}).json()["chat"]["workspace_path"] == str(folder)
    assert client.post("/api/chats", json={"brain": "codex", "workspace_path": str(folder)}).json()["chat"]["workspace_path"] == str(folder)
    calls = []

    async def reply(chat_id, brain, content, cwd=None):
        calls.append((chat_id, brain, content, cwd))

    monkeypatch.setattr(main, "_auto_reply_master_chat", reply)
    for payload in ({"content": "hello"}, {"content": "hello", "subdir": ""}):
        assert client.post(url + '/messages', json=payload).status_code == 200
        # A portal call also ensures any scheduled coroutine got a loop turn.
        client.portal.call(asyncio.sleep, 0)
    assert calls == [(chat["chat_id"], "codex", "hello", str(folder))] * 2
    assert client.patch(url, json={"workspace_path": ""}).json()["chat"]["workspace_path"] == ""
    assert client.patch(url, json={"title": "Renamed"}).json()["chat"]["title"] == "Renamed"
    events = {r["event"] for r in main.state.db.list_audit()}
    assert {"master_chat_updated", "master_chat_renamed"} <= events


def test_workspaces_ui_contract(tmp_path):
    html = Path("master/static/index.html").read_text(encoding="utf-8")
    for needle in ("pickAndImportWorkspace", "chatWorkspaceModal", "绑定/切换工作区", "cliWorkspaceImportBtn", "electronAPI", "已引入本地工作区", "桌面项目目录"):
        assert needle in html
    assert html.index('<dialog id="chatWorkspaceModal"') < html.index('<script>')
    script = tmp_path / "workspaces.js"
    script.write_text(html.split('<script>', 1)[1].split('</script>', 1)[0], encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
