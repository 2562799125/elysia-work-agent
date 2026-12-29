"""Persistence and orchestration coverage for pipeline chat messages."""
import asyncio

from master.db import Database
from master.orchestrator import Orchestrator


async def noop(*args, **kwargs):
    return True


def test_pipeline_messages_persist_and_are_returned(tmp_path):
    db = Database(tmp_path / "messages.db")
    pipeline_id = db.create_pipeline("ship chat", ".", "pytest")
    message_id = db.add_pipeline_message(pipeline_id, sender_slot="operator", sender_role="user", kind="chat", content="请汇报进度")
    assert message_id == 1
    assert db.list_pipeline_messages(pipeline_id)[0]["content"] == "请汇报进度"
    assert db.get_pipeline(pipeline_id)["messages"][0]["sender_role"] == "user"


def test_orchestrator_writes_requirement_and_plan_handoff_messages(tmp_path):
    db = Database(tmp_path / "orchestrator.db")
    orch = Orchestrator(db, lambda role, idle: [], noop, noop)
    pipeline = asyncio.run(orch.start_pipeline("实现群聊", ".", planner_mode="external"))
    pipeline_id = pipeline["pipeline_id"]
    assert db.list_pipeline_messages(pipeline_id)[0]["kind"] == "requirement"
    result = asyncio.run(orch.submit_plan(pipeline_id, [{"title": "消息接口"}], "planner-1"))
    messages = db.list_pipeline_messages(pipeline_id)
    assert result["messages"][-1]["kind"] == "handoff"
    assert any(item["sender_role"] == "planner" for item in messages)
