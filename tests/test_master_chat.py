"""Persistence and contract tests for the unified master chat."""
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from master.db import Database
from master.main import ALLOWED_CHAT_BRAINS, create_master_chat


def test_chat_brain_contract_rejects_api():
    with pytest.raises(HTTPException) as error:
        # Call the endpoint function directly so this remains independent of
        # the process-wide HUB_TOKEN used by the other API tests.
        import asyncio
        asyncio.run(create_master_chat({"brain": "api"}))
    assert error.value.status_code == 400
    assert "api" not in ALLOWED_CHAT_BRAINS


def test_chat_persistence_and_session_update():
    with tempfile.TemporaryDirectory() as directory:
        db = Database(Path(directory) / "chat.db")
        chat = db.create_master_chat("codex", "需求会话")
        first = db.add_master_chat_message(chat["chat_id"], "user", "实现功能", "codex")
        db.update_master_chat_session(chat["chat_id"], "session-123")
        loaded = db.get_master_chat(chat["chat_id"])
        assert loaded["external_session_id"] == "session-123"
        assert loaded["messages"][0]["id"] == first["id"]
        assert loaded["messages"][0]["content"] == "实现功能"


def test_chat_dispatch_message_is_system_record():
    with tempfile.TemporaryDirectory() as directory:
        db = Database(Path(directory) / "chat.db")
        chat = db.create_master_chat("gemini")
        db.add_master_chat_message(chat["chat_id"], "user", "修复测试", "gemini")
        db.add_master_chat_message(chat["chat_id"], "system", "已派发流水线 pipeline-1", "gemini")
        assert db.get_master_chat(chat["chat_id"])["messages"][-1]["role"] == "system"
