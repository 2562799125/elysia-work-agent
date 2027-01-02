import json
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import start_local
from mac_mcp import codex_mac_server as mac
from master import main


def rpc(client, method, **params):
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert response.status_code == 200
    return response.json()["result"]


def call(client, name, **args):
    return rpc(client, "tools/call", name=name, arguments=args)


@pytest.fixture
def client(tmp_path):
    token = secrets.token_hex()
    with TestClient(mac.create_app(tmp_path, token), headers={"Authorization": "Bearer " + token}) as c:
        yield c


@pytest.mark.parametrize("token", ["", "configured"])
def test_auth(tmp_path, token):
    with TestClient(mac.create_app(tmp_path, token)) as c:
        for auth in ("", "Bearer wrong"):
            assert c.post("/mcp", headers={"Authorization": auth}).status_code == 401


def test_handshake(client, tmp_path):
    res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "2024-11-05"}})
    assert res.json()["result"]["serverInfo"] == {"name": "codex-mac", "version": "1.0.0"}
    client.headers["Mcp-Session-Id"] = res.headers["Mcp-Session-Id"]
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert rpc(client, "notifications/initialized") == {}
    tools = {t["name"] for t in rpc(client, "tools/list")["tools"]}
    assert tools == {"workspace_info", "list_directory", "read_file", "ask_codex", "task_status", "cancel_task"}
    info = main._codex_tool_data(call(client, "workspace_info"))
    assert info["platform"] == "darwin" and info["version"] == "1.0.0"
    assert info["workspace_root"] == str(tmp_path.resolve())
    assert info["active_job_id"] is None and set(info["enabled_tools"]) == tools


def test_files(client, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b.txt").write_text("中文" + "x" * mac.PAGE + "\nAPI_KEY=hidden-value")
    rows = call(client, "list_directory", offset=1)["structuredContent"]["entries"]
    assert rows == [{"name": "b.txt", "type": "file"}]
    page = call(client, "read_file", path="b.txt")["structuredContent"]
    assert page["content"].startswith("中文") and page["truncated"]
    end = call(client, "read_file", path="b.txt", offset=page["next_offset"])
    assert "hidden-value" not in str(end) and "[REDACTED]" in str(end)
    assert call(client, "read_file", path="b.txt", offset=-1)["isError"]


def test_denied(client, tmp_path):
    (tmp_path / ".codex").mkdir()
    for name in [".env", ".env.local", ".codex/config.toml", "auth.json", "id_ed25519", "server.pem"]:
        (tmp_path / name).write_text("blocked")
        assert call(client, "read_file", path=name)["isError"]
    (tmp_path / "out").symlink_to(tmp_path.parent)
    (tmp_path / "alias").symlink_to(tmp_path / ".env")
    assert call(client, "list_directory")["structuredContent"]["entries"] == []
    (tmp_path / "key.txt").write_text("-----BEGIN OPENSSH PRIVATE KEY-----")
    for path in ["alias", "key.txt", "out/file", "/etc/hosts", "../other"]:
        assert call(client, "read_file", path=path)["isError"]
    for path in ["..", "out", ".codex", str(tmp_path.parent)]:
        assert call(client, "list_directory", path=path)["isError"]
        assert call(client, "ask_codex", project=path, question="test")["isError"]


def test_ask_status_and_cancel(tmp_path):
    entered = threading.Event()
    token = secrets.token_hex()

    def runner(ws, question, project, stop):
        if question == "wait":
            entered.set()
            stop.wait(5)
        return "answer " + token

    with TestClient(mac.create_app(tmp_path, token, runner), headers={"Authorization": "Bearer " + token}) as c:
        reply = call(c, "ask_codex", question="read")
        assert reply["content"][0]["text"] == "answer [REDACTED]"
        job = reply["structuredContent"]
        assert job["status"] == "completed"
        assert call(c, "task_status", job_id=job["job_id"])["structuredContent"] == job
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(call, c, "ask_codex", question="wait")
            assert entered.wait(3)
            jid = call(c, "workspace_info")["structuredContent"]["active_job_id"]
            assert call(c, "task_status", job_id=jid)["structuredContent"]["status"] == "running"
            assert not call(c, "cancel_task", job_id=jid)["isError"]
            assert pending.result(timeout=2)["structuredContent"]["status"] == "cancelled"


def test_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.delenv("MCP_SLOT_BINDINGS", raising=False)
    monkeypatch.setenv("CODEX_MAC_TOKEN", secrets.token_hex())
    monkeypatch.setenv("CODEX_MAC_PORT", "25000")
    slot = {"slot_id": "mac-codex", "agent_backends": [{"id": "cli:codex"}]}
    assert {"cli:codex", "mcp:codex-mac"} <= {r["id"] for r in main.effective_backends(slot, [])}
    assert main._mcp_servers_config()["codex-mac"]["url"] == "http://127.0.0.1:25000/mcp"
    assert "Authorization" not in json.dumps(main._mcp_public_servers())
    assert main._matches_slot("codex-mac", {"url": "http://localhost/mcp"}, slot)
    assert not main._matches_slot("codex-mac", {"url": "http://example.org/mcp"}, slot)
    assert not main._matches_slot("codex-mac", {"url": "http://localhost/mcp", "slot_bindings": []}, slot)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("gemini_state", ["cli", "app", "none"])
def test_launch(tmp_path, monkeypatch, enabled, gemini_state, capsys):
    from unittest.mock import Mock
    token = secrets.token_hex()
    monkeypatch.setattr(start_local, "ROOT", tmp_path)
    monkeypatch.setattr(start_local, "MASTER_DIR", tmp_path / "master")
    monkeypatch.delenv("CODEX_MAC_TOKEN", raising=False)
    monkeypatch.setenv("HUB_TOKEN", "fixture")
    monkeypatch.setenv("LOCAL_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(start_local, "_has_gemini_cli", lambda: gemini_state == "cli")
    monkeypatch.setattr(start_local, "_has_gemini_app", lambda: gemini_state == "app")
    if enabled:
        (tmp_path / ".env").write_text("CODEX_MAC_TOKEN=" + token)
    popen = Mock(return_value=Mock(poll=lambda: 0, returncode=0))
    monkeypatch.setattr(start_local.subprocess, "Popen", popen)
    monkeypatch.setattr(start_local.signal, "signal", Mock())
    monkeypatch.setattr(start_local.time, "sleep", Mock())
    assert start_local.main() == 0
    commands = [c.args[0] for c in popen.call_args_list]
    assert sum("codex_mac_server.py" in str(cmd) for cmd in commands) == int(enabled)
    expected_slots = ["mac-codex", "mac-antigravity"]
    if gemini_state != "none":
        expected_slots.insert(1, "mac-gemini")
    assert [cmd[cmd.index("--slot-id")+1] for cmd in commands if "--slot-id" in cmd] == expected_slots
    assert token not in str(commands) + capsys.readouterr().out


def test_cli_subprocess(tmp_path, monkeypatch):
    # Exercise the real subprocess boundary without network or a Codex account.
    stub = tmp_path / "codex"
    stub.write_text("""#!/bin/sh
test "$1 $2 $3" = 'exec -s read-only' || exit 1
for arg do
    test "$arg" != '--ephemeral' || exit 3
done
test -z "$CODEX_MAC_TOKEN$HUB_TOKEN" || exit 2
/bin/cat
""")
    stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("CODEX_MAC_TOKEN", secrets.token_hex())
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "project").mkdir()
    (tmp_path / "project/main.py").write_text("sample_source\npassword=hidden")
    (tmp_path / "project/.env").write_text("hidden")
    (tmp_path / "outside.py").write_text("hidden")
    (tmp_path / "project/link.py").symlink_to(tmp_path / "outside.py")
    ws = mac.Workspace(tmp_path, "")
    result = mac.run_codex(ws, "hello", "project", threading.Event())
    assert "sample_source" in result and "hidden" not in result


def test_master_transport(tmp_path, monkeypatch):
    import asyncio
    import httpx

    token = secrets.token_hex()
    monkeypatch.setenv("MCP_CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("CODEX_MAC_TOKEN", token)
    monkeypatch.setenv("CODEX_MAC_PORT", "24782")
    transport = httpx.ASGITransport(app=mac.create_app(tmp_path, token))
    client_class = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_class(transport=transport, **kw))

    async def exchange():
        config = main._mcp_servers_config()["codex-mac"]
        request = main._mcp_http_request
        init, session = await request(config, "initialize", {"protocolVersion": "2024-11-05"})
        assert session and init["result"]["serverInfo"]["name"] == "codex-mac"
        await request(config, "notifications/initialized", {}, session)
        response, _ = await request(config, "tools/call", {"name": "workspace_info"}, session)
        assert main._codex_tool_data(response)["platform"] == "darwin"

    asyncio.run(exchange())


def test_cli_guards(monkeypatch):
    monkeypatch.delenv("CODEX_MAC_TOKEN", raising=False)
    monkeypatch.setattr("sys.argv", ["codex_mac_server.py"])
    with pytest.raises(SystemExit) as missing:
        mac.main()
    assert missing.value.code == 2
    monkeypatch.setenv("CODEX_MAC_TOKEN", secrets.token_hex())
    monkeypatch.setattr("sys.argv", ["codex_mac_server.py", "--host", "0.0.0.0"])
    with pytest.raises(SystemExit) as public:
        mac.main()
    assert public.value.code == 2


def test_real_process_cancel(tmp_path, monkeypatch):
    stub = tmp_path / "codex"
    stub.write_text("#!/bin/sh\nexec /bin/sleep 15\n")
    stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    launched = threading.Event()
    popen = mac.subprocess.Popen
    children = []

    def capture(*args, **kwargs):
        children.append(popen(*args, **kwargs))
        launched.set()
        return children[-1]

    monkeypatch.setattr(mac.subprocess, "Popen", capture)
    service = mac.Service(mac.Workspace(tmp_path, ""), mac.run_codex)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(service.ask, "wait")
        assert launched.wait(3)
        service.call("cancel_task", {"job_id": service.active})
        assert job.result(timeout=3)["status"] == "cancelled"
        assert children[0].poll() is not None


def test_session_survives_restart(tmp_path):
    token = secrets.token_hex()
    headers = {"Authorization": "Bearer " + token}
    with TestClient(mac.create_app(tmp_path, token), headers=headers) as c1:
        res = c1.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": "2025-06-18"}})
        assert res.status_code == 200
        sid = res.headers["Mcp-Session-Id"]
    # Simulate a fresh restarted server instance with the same token.
    with TestClient(mac.create_app(tmp_path, token), headers={**headers, "Mcp-Session-Id": sid}) as c2:
        ok = call(c2, "workspace_info")
        assert not ok["isError"]
    with TestClient(mac.create_app(tmp_path, token), headers={**headers, "Mcp-Session-Id": "forged.session"}) as c3:
        bad = c3.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert bad.status_code == 404
