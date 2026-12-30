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


def test_slot_affinity_does_not_steal_codex(monkeypatch):
    gemini = {"slot_id": "mac-gemini", "default_backend": "api",
              "agent_backends": [{"id": "cli:codex", "installed": True, "auth_ok": True}]}
    assert main.state.public_slot(gemini)["recommended_backend"] == "api"
    assert main.state.public_slot(gemini)["agent_backend"] == "api"

    agy = {"slot_id": "mac-antigravity", "default_backend": "api",
           "agent_backends": [{"id": "cli:codex", "installed": True, "auth_ok": True},
                               {"id": "cli:agy", "installed": True, "auth_ok": True}]}
    assert main.state.public_slot(agy)["recommended_backend"] == "cli:agy"
    assert main.state.public_slot(agy)["agent_backend"] == "cli:agy"


def test_codex_and_generic_affinity(monkeypatch):
    monkeypatch.setattr(main, "_mcp_servers_config", lambda: {
        "codex-mac": {"url": "http://127.0.0.1:24782/mcp"},
    })
    codex = {"slot_id": "mac-codex", "default_backend": "api",
             "agent_backends": [{"id": "cli:codex", "installed": True, "auth_ok": True}]}
    assert main.state.public_slot(codex)["recommended_backend"] == "mcp:codex-mac"
    generic = {"slot_id": "win-coder-1", "agent_backends": [
        {"id": "cli:remote", "installed": True, "auth_ok": True},
        {"id": "cli:codex", "installed": True, "auth_ok": True},
    ]}
    assert main.state.public_slot(generic)["recommended_backend"] == "cli:codex"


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


@pytest.fixture
def codex_hub(monkeypatch, tmp_path):
    config = {"url": "https://pc/mcp", "slot_bindings": ["win-coder-2"],
              "headers": {"Authorization": "Bearer private-test-marker"}}
    monkeypatch.setattr(main, "_mcp_servers_config", lambda: {"codex-pc": config})
    monkeypatch.setattr(main, "HUB_TOKEN", "test-hub-token")
    hub = main.state
    monkeypatch.setattr(hub, "db", main.Database(tmp_path / "hub.db"))
    monkeypatch.setattr(hub, "broadcast", AsyncMock())
    monkeypatch.setattr(hub.orchestrator, "on_slot_available", AsyncMock())

    async def register(sid):
        ws = AsyncMock()
        ws.headers = {"authorization": "Bearer test-hub-token"}
        ws.client = SimpleNamespace(host="worker")
        msg = {"type": "register", "slot_id": sid, "role": "coder",
               "agent_backend": "api", "agent_backends": [{"id": "cli:codebuddy"}]}
        assert await hub.handle_worker_message(ws, msg, None) == sid
        ws.send_json.reset_mock()
        return hub.slots[sid]

    return register


@pytest.mark.parametrize("sid,expected", [
    ("win-coder-1", "cli:codebuddy"), ("win-coder-2", "mcp:codex-pc"),
])
def test_auto_selection_and_manual_override(codex_hub, sid, expected):
    async def exercise():
        slot = await codex_hub(sid)
        assert slot["agent_backend"] == expected
        public = main.state.public_slot(dict(slot, agent_backend="api"))
        assert public["agent_backend"] == public["recommended_backend"] == expected
        assert public["agent_cli"] == ("codebuddy" if expected.startswith("cli:") else "")
        await main.slot_backend(sid, {"backend": "api"})
        slot = await codex_hub(sid)
        assert slot["manual_backend"] is True
        assert main.state.public_slot(slot)["agent_backend"] == "api"
        response = await main.slot_backend(sid, {"backend": ""})
        assert slot["manual_backend"] is False
        assert slot["agent_backend"] == response["slot"]["agent_backend"] == expected

    asyncio.run(exercise())


@pytest.mark.parametrize("subdir,failed", [("src", False), ("", False), ("src", True)])
def test_slot_ask_uses_mcp_without_worker(monkeypatch, codex_hub, subdir, failed):
    async def exercise():
        sid = "win-coder-2"
        slot = await codex_hub(sid)
        hub = main.state
        marker = "private-test-marker"
        prompt = f"check {marker}"
        session = "test-session-id"
        reply = {"result": {"content": [{"text": f"answer {marker} {session} test-hub-token"}]}}
        rpc = AsyncMock(side_effect=[({}, session), ({}, session),
                                     RuntimeError(marker) if failed else (reply, session)])
        monkeypatch.setattr(main, "_mcp_http_request", rpc)
        done = asyncio.Event()
        events = []

        async def capture(event):
            events.append(event)
            if event["type"] == "task_done":
                done.set()

        hub.broadcast.side_effect = capture
        response = await main.slot_ask(sid, {"prompt": prompt, "subdir": subdir}, SimpleNamespace(headers={}))
        tid = response["task_id"]
        assert response["kind"] == "mcp:codex-pc"
        assert hub.db.get_task(tid)["status"] == "running"
        await asyncio.wait_for(done.wait(), timeout=2)
        assert [c.args[1] for c in rpc.await_args_list] == ["initialize", "notifications/initialized", "tools/call"]
        args = {"question": prompt}
        if subdir:
            args["project"] = subdir
        assert rpc.await_args.args[2:] == ({"name": "ask_codex", "arguments": args}, session)
        slot["ws"].send_json.assert_not_called()
        slot["ws"].send_text.assert_not_called()
        task = hub.db.get_task(tid)
        assert task["status"] == events[-1]["status"] == ("failed" if failed else "succeeded")
        assert task["exit_code"] == int(failed) and task["finished_at"]
        assert task["error"] if failed else "answer" in task["result"]
        assert slot["status"] == "idle" and slot["current_task_id"] is None
        assert events[-1]["task_id"] == tid
        assert any(e["type"] == "log" and e["line"] == events[-1]["output"] for e in events)
        for secret in (marker, session, "test-hub-token"):
            assert secret not in json.dumps([response, events, task, hub.db.list_audit(task_id=tid)])

    asyncio.run(exercise())
