import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from master import main
from worker import pty_manager
from worker.worker import WorkerClient


def test_interactive_terminal(tmp_path, monkeypatch):
    argv = [sys.executable, "-u", "-c", """
import os
print('tokens', os.getenv('HUB_TOKEN'), os.getenv('CODEX_MAC_TOKEN'), os.getenv('DEVICE_TOKEN'))
while True:
    print('\\033[32mreply:' + input() + '\\033[0m', end='', flush=True)
"""]
    monkeypatch.setattr(pty_manager, "commands", lambda: {"cli:codex": argv})

    async def run():
        chunks = []
        arrived = asyncio.Event()

        async def receive(sid, chunk, text):
            assert sid == "test"
            chunks.append((chunk, text))
            if "reply:你好" in "".join(c[1] for c in chunks):
                arrived.set()

        manager = pty_manager.LivePtyManager(receive, tmp_path)
        env = dict(os.environ, HUB_TOKEN="private", CODEX_MAC_TOKEN="private", DEVICE_TOKEN="private")
        with pytest.raises(ValueError):
            await manager.start("test", argv + ["untrusted"], tmp_path, env)
        with pytest.raises(ValueError):
            await manager.start("test", argv, tmp_path.parent, env)
        try:
            await manager.start("test", argv, tmp_path, env)
            assert manager.status()["status"] == "running"
            await manager.write("test", "你好\n")
            await asyncio.wait_for(arrived.wait(), 5)
            raw, clean = ("".join(c[i] for c in chunks) for i in (0, 1))
            assert "tokens None None None" in clean
            assert "private" not in raw
            assert "\033[32m" in raw and "\033" not in clean
            await manager.resize("test", 96, 24)
            if os.name != "nt":
                assert os.get_terminal_size(manager.sessions["test"].fd) == (96, 24)
            await manager.stop("test")
            assert manager.status()["status"] == "stopped"
        finally:
            await manager.close_all()
        assert not manager.sessions

    asyncio.run(run())


def test_worker_pty(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_PTY_ALLOW_SHELL", raising=False)
    worker = WorkerClient(workspace=tmp_path)
    assert "pty" in worker.registration()["capabilities"]
    assert "shell" not in pty_manager.commands()
    with pytest.raises(ValueError):
        worker._pty_directory("..", "demo", False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "--allow-empty", "-qm", "init"], cwd=tmp_path, check=True)
    cwd, branch = worker._pty_directory("", "demo", True)
    assert branch == "agent/pty-demo"
    assert cwd == tmp_path.resolve() / ".agent_worktrees/pty-demo"


def test_terminal_api(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "pty.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    monkeypatch.setattr(main, "state", main.HubState())
    url = "/api/slots/node/pty/"
    with TestClient(main.app) as client:
        assert client.get(url + "status").status_code == 401
        for action in ("input", "resize", "start", "stop"):
            assert client.post(url + action, json={}).status_code == 401
        client.headers.update({"Authorization": "Bearer admin", "X-Operator": "alice"})
        assert client.post(url + "start", json={}).status_code == 409
        with client.websocket_connect("/ws/worker") as worker:
            worker.send_json(dict(type="register", slot_id="node", device_id="node", capabilities=["pty"],
                                  agent_backends=[dict(id="cli:codex", installed=True, available=True),
                                                  dict(id="cli:aider", installed=True, available=False)]))
            assert worker.receive_json()["type"] == "registered"
            for name in ("shell", "cli:aider", "cli:python", "external_mcp", "api"):
                assert client.post(url + "start", json={"backend": name}).status_code == 400
            with client.websocket_connect("/ws/dashboard") as dash:
                assert dash.receive_json()["type"] == "snapshot"
                sid = client.post(url + "start", json={"backend": "cli:codex"}).json()["session_id"]
                start = worker.receive_json()
                assert start["type"] == "pty_start" and start["use_worktree"]
                assert client.post(url + "start", json={}).status_code == 409
                worker.send_json(dict(type="pty_state", status="running", session_id=sid))
                assert dash.receive_json()["status"] == "running"
                assert client.post(url + "input", json=dict(session_id="old", data="x")).status_code == 409
                for data in ("\x03", "\x1b[A", "hello"):
                    assert client.post(url + "input", json=dict(data=data, append_newline=data == "hello")).is_success
                    assert worker.receive_json()["data"] == data + ("\n" if data == "hello" else "")
                assert client.post(url + "resize", json=dict(cols=80, rows=30)).is_success
                assert worker.receive_json()["type"] == "pty_resize"
                worker.send_json(dict(type="pty_output", session_id="old", data="ignore"))
                worker.send_json(dict(type="pty_output", session_id=sid, slot_id="spoof", data="raw", text="界"*30000))
                event = dash.receive_json()
                assert event["slot_id"] == "node" and event["data"] == "raw"
                status = client.get(url + "status").json()
                assert status["pty_state"]["status"] == "running"
                assert status["buffered_output"] == "界" * (65536 // 3)
                assert client.post(url + "stop", json={}).is_success
                assert worker.receive_json()["type"] == "pty_stop"
                worker.send_json(dict(type="pty_state", session_id=sid, status="stopped", exit_code=0))
                assert dash.receive_json()["status"] == "stopped"
                assert [r["operator"] for r in main.state.db.list_audit(task_id=sid)] == ["alice", "alice"]
                assert client.post(url + "input", json=dict(data="x")).status_code == 409
                sid = client.post(url + "start", json={}).json()["session_id"]
                assert worker.receive_json()["session_id"] == sid
                worker.send_json(dict(type="pty_state", status="running", session_id=sid))
                assert dash.receive_json()["status"] == "running"
                worker.send_json(dict(type="pty_output", session_id=sid, data="only-in-memory"))
                assert dash.receive_json()["text"] == "only-in-memory"
        status = client.get(url + "status").json()
        assert status["pty_state"]["status"] == "stopped"
        assert status["buffered_output"] == "only-in-memory"
        with sqlite3.connect(main.DB_PATH) as db:
            assert "only-in-memory" not in "".join(db.iterdump())


@pytest.mark.parametrize("pipe", [False, True])
def test_worker_round_trip_and_cleanup(tmp_path, monkeypatch, pipe):
    if pipe:
        monkeypatch.setattr(pty_manager, "WINDOWS", True)
        monkeypatch.setitem(sys.modules, "winpty", None)
    argv = [sys.executable, "-u", "-c", """
while True:
    print('ack-' + input(), end='', flush=True)
"""]
    monkeypatch.setattr(pty_manager, "commands", lambda: {"cli:codex": argv})

    async def run():
        worker = WorkerClient(workspace=tmp_path)
        events = []
        received = asyncio.Event()

        async def send(event):
            events.append(event)
            if "ack-2" in "".join(e.get("text", "") for e in events):
                received.set()

        worker.send = send
        await worker.handle(dict(type="pty_start", backend="shell", session_id="bad", use_worktree=False))
        assert events.pop()["status"] == "failed"
        await worker.handle(dict(type="pty_start", backend="cli:codex", session_id="demo", use_worktree=False))
        try:
            assert events[0]["status"] == "running"
            if pipe:
                assert events[0]["transport"] == "pipe"
            await worker.handle(dict(type="pty_resize", cols=100, rows=40))
            for n in (1, 2):
                await worker.handle(dict(type="pty_input", data=f"{n}\n"))
            await asyncio.wait_for(received.wait(), 5)
            assert "ack-1" in "".join(e.get("text", "") for e in events)
        finally:
            await worker.stop()
        assert events[-1]["status"] == "stopped"
        assert not worker.pty.sessions

    asyncio.run(run())


def test_global_cli_hub_contract():
    html = (Path(__file__).resolve().parents[1] / "master" / "static" / "index.html").read_text()
    assert 'id="globalModeSwitch"' in html
    assert 'id="cliHubView"' in html
    assert 'id="cliHubGrid"' in html
    assert 'id="cliBroadcastForm"' in html
    assert 'const ptyMap=new Map()' in html
    script = html.split('<script>', 1)[1].split('</script>', 1)[0]
    assert '#ptyModes' not in script and '#desktopMode' not in script and '#ptyMode' not in script
    assert "$('#cliStartAll').onclick" in script
    assert "$('#cliStopAll').onclick" in script
    assert ".map(c=>c.dataset.cliCard)" in script
    assert "$('#switchCliShortcut').onclick" in script
    shortcut = script.split("$('#switchCliShortcut').onclick", 1)[1].split('};', 1)[0]
    assert 'hydratePtyStatuses()' in shortcut
    workspace = script.split('function renderWorkspace(){', 1)[1].split('function renderSlots', 1)[0]
    assert 'hydratePtyStatuses()' not in workspace
    assert "querySelector('[data-cli-output]')" in script
    assert '.pty-live-tag' in html
    assert '"pty_status"' in __import__("inspect").getsource(main.HubState.public_slot)
