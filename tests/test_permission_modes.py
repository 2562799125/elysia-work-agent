"""Focused tests for persistent per-chat permission modes."""

import asyncio
import sqlite3

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from master import main
from master.db import Database


@pytest.mark.parametrize(
    ("brain", "mode", "expected"),
    [
        ("codex", "review", ["/bin/codex", "exec", "-s", "read-only", "hello"]),
        ("codex", "auto", ["/bin/codex", "exec", "-s", "workspace-write", "hello"]),
        ("codex", "turbo", ["/bin/codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "hello"]),
        ("agy", "review", ["/bin/agy", "-p", "hello", "--mode", "plan", "--output-format", "text", "--print-timeout", "120s"]),
        ("agy", "auto", ["/bin/agy", "-p", "hello", "--mode", "auto", "--output-format", "text", "--print-timeout", "120s"]),
        ("agy", "turbo", ["/bin/agy", "-p", "hello", "--mode", "auto", "--dangerously-skip-permissions", "--output-format", "text", "--print-timeout", "120s"]),
        ("gemini", "review", ["/bin/gemini", "-p", "hello"]),
        ("gemini", "auto", ["/bin/gemini", "-p", "hello"]),
        ("gemini", "turbo", ["/bin/gemini", "-p", "hello"]),
    ],
)
def test_build_cli_args(brain, mode, expected):
    assert main._build_cli_args(f"/bin/{brain}", brain, "hello", mode) == expected


def test_permission_mode_migration_and_crud(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE master_chats (
                chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, brain TEXT NOT NULL,
                external_session_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
                updated_at REAL NOT NULL)"""
        )
        conn.execute("INSERT INTO master_chats VALUES ('legacy', 'Legacy', 'codex', '', 1, 1)")

    db = Database(db_path)
    legacy = db.get_master_chat("legacy", include_messages=False)
    assert legacy["permission_mode"] == "review"

    created = db.create_master_chat("agy", permission_mode="auto")
    assert created["permission_mode"] == "auto"
    updated = db.update_master_chat_permission_mode(created["chat_id"], "turbo")
    assert updated["permission_mode"] == "turbo"

    default = db.create_master_chat("gemini")
    assert default["permission_mode"] == "review"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "permission-admin")
    monkeypatch.setattr(main, "state", main.HubState())
    with TestClient(main.app, headers={"Authorization": "Bearer permission-admin"}) as app:
        yield app


def test_chat_permission_mode_api_and_message_forwarding(client, monkeypatch):
    created = client.post("/api/chats", json={"brain": "gemini", "permission_mode": " AUTO "})
    assert created.status_code == 200
    chat = created.json()["chat"]
    assert chat["permission_mode"] == "auto"

    assert client.post("/api/chats", json={"brain": "gemini", "permission_mode": "invalid"}).status_code == 400

    url = f"/api/chats/{chat['chat_id']}"
    patched = client.patch(url, json={"permission_mode": " TURBO "})
    assert patched.status_code == 200
    assert patched.json()["chat"]["permission_mode"] == "turbo"
    assert client.patch(url, json={"permission_mode": "invalid"}).status_code == 400
    assert any(row["event"] == "master_chat_updated" for row in main.state.db.list_audit(task_id=chat["chat_id"]))

    forwarded = []

    async def fake_auto_reply(chat_id, brain, prompt, cwd=None, permission_mode="review"):
        forwarded.append((chat_id, brain, prompt, cwd, permission_mode))

    monkeypatch.setattr(main, "_auto_reply_master_chat", fake_auto_reply)
    response = client.post(url + "/messages", json={"content": "hello", "permission_mode": " AUTO "})
    assert response.status_code == 200
    client.portal.call(asyncio.sleep, 0)
    assert forwarded == [(chat["chat_id"], "gemini", "hello", main._resolve_chat_cwd(None), "auto")]

    invalid_message = client.post(url + "/messages", json={"content": "hello", "permission_mode": "invalid"})
    assert invalid_message.status_code == 400


def test_permission_mode_validation_defaults_and_rejects_invalid():
    assert main._validated_permission_mode(None) == "review"
    assert main._validated_permission_mode("  ") == "review"
    assert main._validated_permission_mode(" AUTO ") == "auto"
    with pytest.raises(HTTPException) as error:
        main._validated_permission_mode("unsafe")
    assert error.value.status_code == 400

