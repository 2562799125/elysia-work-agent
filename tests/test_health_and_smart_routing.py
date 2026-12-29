"""Coverage for external-MCP routing and slot command/health boundaries."""
import asyncio
import pytest
from fastapi import HTTPException

from master.main import HubState, slot_health
from master.orchestrator import Orchestrator


class DummyDB:
    def create_pipeline(self, *args, **kwargs): pass
    def update_pipeline(self, *args, **kwargs): pass
    def list_plugins(self, slot_id, operator=None): return []


async def _noop(*args, **kwargs):
    return True


def test_external_mcp_slots_are_detected_only_when_mode_is_blank():
    slots = [{"slot_id": "mcp", "role": "planner", "status": "idle", "agent_backend": "external_mcp"}]
    orch = Orchestrator(DummyDB(), lambda role, idle: slots if role == "planner" else [], _noop, _noop)
    result = asyncio.run(orch.start_pipeline("r", "."))
    assert result["planner_mode"] == "external"
    assert result["status"] == "waiting_planner"


def test_explicit_planner_mode_is_preserved():
    slots = [{"slot_id": "mcp", "role": "planner", "status": "idle", "agent_backend": "external_mcp"}]
    orch = Orchestrator(DummyDB(), lambda role, idle: slots if role == "planner" else [], _noop, _noop)
    result = asyncio.run(orch.start_pipeline("r", ".", planner_mode="internal"))
    assert result["planner_mode"] == "internal"


def test_slot_health_returns_contract_and_404_for_unknown():
    state = HubState()
    state.slots["s1"] = {"slot_id": "s1", "device_id": "d1", "status": "idle", "worker_version": "1", "last_seen": 1.0, "capabilities": ["command"], "current_task_id": None}
    original = __import__("master.main", fromlist=["state"]).state
    module = __import__("master.main", fromlist=["state"])
    module.state = state
    try:
        value = asyncio.run(slot_health("s1"))
        assert value["slot_id"] == "s1"
        assert value["plugin_count"] == 0
        with pytest.raises(HTTPException) as exc:
            asyncio.run(slot_health("missing"))
        assert exc.value.status_code == 404
    finally:
        module.state = original

