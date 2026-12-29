import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from master import main
from worker import agent_runner
from worker.worker import WorkerClient


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.delenv("MCP_SLOT_BINDINGS", raising=False)
    monkeypatch.setattr(main, "_mcp_health", {})
    monkeypatch.setattr(main.state, "slots", {})
    monkeypatch.setattr(main.state.pool, "status", lambda: [{"available": True}])


def rows(slot):
    return {item["id"]: item for item in main.effective_backends(slot)}


@pytest.mark.parametrize("source", ["auth.json", "config.toml", "env", None])
def test_read_only_probe(monkeypatch, tmp_path, source):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    marker = "private-test-marker"
    if source == "env":
        monkeypatch.setenv("OPENAI_API_KEY", marker)
    elif source:
        (tmp_path / ".codex").mkdir()
        (tmp_path / ".codex" / source).write_text(marker)
    monkeypatch.setattr(agent_runner.shutil, "which", lambda exe: exe if exe == "codex" else None)
    with monkeypatch.context() as ctx:
        forbidden = Mock(side_effect=AssertionError("unexpected file read or process"))
        ctx.setattr(Path, "open", forbidden)
        ctx.setattr("builtins.open", forbidden)
        ctx.setattr(agent_runner.subprocess, "Popen", forbidden)
        result = agent_runner.probe_backends()
        forbidden.assert_not_called()
    assert marker not in json.dumps(result)
    codex = next(row for row in result if row["id"] == "cli:codex")
    assert codex["installed"]
    assert codex["available"] is codex["auth_ok"] is bool(source)
    assert codex["recommended"] is bool(source)


def test_registration_and_dispatch_are_per_device(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "private-test-marker")
    monkeypatch.setenv("AGENT_BACKEND", "cli:codex")
    monkeypatch.setattr("worker.worker.reload_agent_plugins", lambda: [])
    for sid, installed in [("a", True), ("b", False)]:
        monkeypatch.setattr(agent_runner.shutil, "which",
                            lambda exe: exe if installed or exe == "aider" else None)
        worker = WorkerClient(slot_id=sid, workspace=tmp_path)
        slot = worker.registration()
        assert "private-test-marker" not in json.dumps(slot)
        slot["ws"] = AsyncMock()
        main.state.slots[sid] = slot
    a, b = main.state.slots.values()
    assert rows(a)["cli:codex"]["available"]
    assert not rows(b)["cli:codex"]["available"]
    assert rows(b)["cli:codex"]["status_reason"] == "未安装"
    assert main.state.public_slot(b)["recommended_backend"] == "cli:aider"
    for slot in (a, b):
        assert main.state.orchestrator._slot_supports_backend(
            main.state.public_slot(slot), "cli:codex") is (slot is a)
    for key in ("cli:codex", "cli:unknown"):
        with pytest.raises(HTTPException) as error:
            asyncio.run(main.slot_backend("b", {"agent_backend": key}))
        assert error.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(main.slot_ask("b", {"prompt": "test"}, SimpleNamespace(headers={})))
    assert not asyncio.run(main.state.dispatch_agent_task(b, "t", "coder", {}))
    assert b["status"] == "idle"
    b["ws"].send_text.assert_not_called()
    b["ws"].send_json.assert_not_called()
    worker.agent_runner.run_agent = AsyncMock()
    assert asyncio.run(worker._run_agent_task("t", {"agent_backend": "cli:codex"}))[0] != 0
    worker.agent_runner.run_agent.assert_not_called()


@pytest.mark.parametrize("response,expected,summary", [
    (401, "unauthorized", "HTTP 401 · 未授权（请检查配置）"),
    (403, "forbidden", "HTTP 403 · 凭据可能已失效，请验证最新配置"),
    (404, "unavailable", None), (429, "unavailable", None), (503, "unavailable", None),
    (httpx.ReadTimeout, "stalled", "状态查询超时"),
    (httpx.ConnectError, "unavailable", "无法获取 codex-pc 状态"),
])
def test_status_preserves_only_safe_error(monkeypatch, response, expected, summary):
    marker = "private-test-marker"
    config = {"url": f"https://a/?key={marker}", "headers": {"Authorization": marker}}
    monkeypatch.setattr(main, "_mcp_servers_config", lambda: {"codex-pc": config})

    async def post(*args, **kwargs):
        if isinstance(response, int):
            return httpx.Response(response, text=marker, headers={"Authorization": marker})
        raise response(marker)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = asyncio.run(main.codex_pc_status())
    assert result["state"] == expected
    assert result["http_status"] == (response if isinstance(response, int) else None)
    if summary:
        assert result["summary"] == summary
    slot = {"slot_id": "a", "host_name": "a"}
    assert not rows(slot)["mcp:codex-pc"]["available"]
    assert marker not in json.dumps([result, main.state.public_slot(slot)])


def test_priority_binding_and_legacy(monkeypatch, tmp_path):
    config = {"url": "http://100.64.2.3:8080/mcp"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcpServers": {"codex-pc": config}}))
    codex = {"id": "cli:codex", "installed": True, "auth_ok": True}
    other = {"id": "cli:remote", "label": "Remote"}
    slot = {"slot_id": "a", "agent_backends": [other, codex]}

    def best():
        return main.state.public_slot(slot)["recommended_backend"]

    assert best() == "cli:codex"
    codex["auth_ok"] = False
    assert best() == "cli:remote"
    other["available"] = False
    assert best() == "api"
    monkeypatch.setattr(main.state.pool, "status", lambda: [{"available": False}])
    assert best() is None
    slot["host_name"] = "100.64.2.3"
    codex["auth_ok"] = True
    assert best() == "mcp:codex-pc"
    assert not main.state.orchestrator._slot_supports_backend(main.state.public_slot(slot), best())
    legacy = {"slot_id": "win-coder-2"}
    assert "mcp:codex-pc" in rows(legacy)
    path.write_text(json.dumps({"mcpServers": {"codex-pc": config}, "slot_bindings": {"codex-pc": ["b"]}}))
    assert "mcp:codex-pc" not in rows(legacy)
    assert best() == "cli:codex"
    assert "mcp:codex-pc" in rows({"slot_id": "b"})
    monkeypatch.setenv("MCP_SLOT_BINDINGS", '{"codex-pc":"a"}')
    assert best() == "mcp:codex-pc"
