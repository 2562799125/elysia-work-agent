import shutil
import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from master import main
from worker import agent_runner, pty_manager
from worker.worker import WorkerClient


def test_cli_project_picker_contract_and_chat_cwd(tmp_path, monkeypatch):
    html = Path("master/static/index.html").read_text()
    assert 'id="cliProjectSelect"' in html and 'id="cliProjectRefresh"' in html
    assert "agentWorkbenchCliProject" in html and "/api/slots/${encodeURIComponent(slots[0].slot_id)}/dirs" in html
    assert "subdir:($('#cliProjectSelect')?.value||$('#cliSubdir')?.value||'').trim()" in html
    monkeypatch.setenv("LOCAL_WORKSPACE", str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    assert main._resolve_chat_cwd("project") == str(project.resolve())
    with pytest.raises(main.HTTPException) as exc:
        main._resolve_chat_cwd("../outside")
    assert exc.value.status_code == 400


def test_worker_list_dirs_rpc_contract(tmp_path):
    source = Path("worker/worker.py").read_text()
    for name in ("list_dirs", "list_dirs_req", "node_modules", ".agent_worktrees"):
        assert name in source
    assert "cwd escapes WORKSPACE_ROOT" in source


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
    monkeypatch.setenv("AGENT_MAX_PTY_PER_SLOT", "1")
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
    assert 'id="cliHubView" class="cli-hub-view grid-closed" hidden' in html
    assert 'id="cliHubGrid"' in html
    assert 'body.cli-mode #sidebar{display:none!important}' in html and 'id="cliNeedsBadge"' in html
    assert 'id="cliChatSidebar" class="master-chat-list">' in html
    assert 'aria-controls="cliChatSidebar" aria-expanded="true"' in html
    assert "localStorage.getItem('agentWorkbenchChatRail') !== 'false'" in html
    assert "localStorage.getItem('agentWorkbenchCliGridOpen') === 'true'" in html
    assert '今天想让哪台电脑帮你做什么？' in html
    for starter in ('检查当前项目测试', '查看 Git 状态与改动', '总结各节点当前状态'):
        assert f'data-cli-starter="{starter}"' in html
    assert '.cli-card.compact' in html and 'data-cli-toggle-expand' in html
    assert 'id="cliBroadcastForm"' in html
    assert 'id="duoViewBtn"' in html
    assert 'id="duoView"' in html
    assert 'id="duoSourceSelect"' in html
    assert 'id="duoTargetSelect"' in html
    assert 'id="duoComposeForm"' in html
    assert 'agentWorkbenchDuoTargets' in html
    assert 'id="duoTargetsList"' in html
    assert 'id="duoTargetCount"' in html
    assert 'id="duoAddAllTargets"' in html
    assert 'data-duo-remove=' in html
    assert 'Promise.allSettled(state.duo.targetIds' in html
    assert 'id="duoRefreshTarget"' in html
    assert "selectDuoTarget(id)" in html and "else if(state.viewMode==='duo'&&duoOnline(slot))" in html
    assert "value>1e12?value:value*1000" in html
    assert "status==='idle'||pty.status==='running')?'online'" in html
    assert 'id="theaterViewBtn"' not in html
    assert 'id="theaterView"' not in html
    assert '协作剧场' not in html
    assert "viewMode:localStorage.getItem('agentWorkbenchView')||'duo'" in html
    hub = html.split('id="cliHubView"', 1)[1].split('id="gridView"', 1)[0]
    hero = hub.split('id="cliHeroCard"', 1)[1].split('id="cliHubToolbar"', 1)[0]
    duo = html.split('id="duoView"', 1)[1].split('id="cliHubView"', 1)[0]
    assert 'id="duoSourceOpen"' in duo and '打开软件' in duo
    assert 'openBrainApp' not in html
    brains = hero.split('id="masterChatBrain"', 1)[1].split('</select>', 1)[0]
    assert 'value="antigravity"' not in brains
    assert brains.count('<option') == 3
    assert 'value="agy">Antigravity CLI (agy)' in brains
    assert "agy" in pty_manager.CLI_NAMES
    assert "cli:agy" in agent_runner.AGENT_ADAPTERS
    assert "agy" in main.ALLOWED_CHAT_BRAINS
    assert 'value="codex">Codex CLI' in brains and 'value="gemini">Gemini CLI' in brains
    assert 'syncCliBrainOptions' in html
    assert '桌面端历史 · Antigravity（只读）' in html
    assert '该会话属于桌面端 Antigravity' in html
    assert html.count('id="cliHeroCard"') == 1
    for obsolete in ('cliHeroTabs', 'data-cli-hero', 'agentWorkbenchCliHero', 'state.cliHero',
                     'masterChatCompose', 'masterChatInput', 'masterChatViewBtn'):
        assert obsolete not in html
    for control in ('cliChatSidebar', 'toggleChatRail', 'newMasterChat', 'masterChatList',
                    'masterChatMessages', 'masterChatBrain', 'toggleCliGrid', 'toggleCliGridSide', 'cliPipelineRow',
                    'masterChatRepo', 'masterChatSlot', 'masterChatDispatch'):
        assert f'id="{control}"' in hero
    assert html.count('id="cliBroadcastForm"') == 1
    form = hero.split('id="cliBroadcastForm"', 1)[1].split('</form>', 1)[0]
    assert hub.index('id="cliBroadcastForm"') < hub.index('id="cliHubGrid"')
    for needle in ('id="cliTargetChips"', 'id="cliAutoStart" checked', '全选可用', '仅 Mac',
                   '仅 Windows', '仅运行中', '清空', 'id="cliPlanBtn"', '聊规划', '直发选中 CLI',
                   '<textarea id="cliBroadcastInput" rows="2"'):
        assert needle in form
    assert '一键填到输入框' in html
    assert 'const ptyMap=new Map()' in html
    script = html.split('<script>', 1)[1].split('</script>', 1)[0]
    assert '#ptyModes' not in script and '#desktopMode' not in script and '#ptyMode' not in script
    assert "$('#cliStartAll').onclick" in script
    assert "$('#cliStopAll').onclick" in script
    assert ".map(c=>c.dataset.cliCard)" in script
    migration = script.split("if(state.viewMode==='chat'||state.viewMode==='theater'){", 1)[1].split('}', 1)[0]
    assert "state.viewMode='duo'" in migration
    assert "localStorage.setItem('agentWorkbenchView','duo')" in migration
    assert "$('#switchCliShortcut').onclick=()=>setGlobalMode('cli')" in script
    assert "if(mode==='cli')refreshCliHub()" in script
    refresh = script.split('function refreshCliHub(){', 1)[1].split('}', 1)[0]
    assert "if(state.globalMode==='cli')refreshCliHub()" in script
    assert 'hydratePtyStatuses()' in refresh
    assert "loadMasterChats()" in refresh
    workspace = script.split('function renderWorkspace(){', 1)[1].split('function renderSlots', 1)[0]
    assert 'hydratePtyStatuses()' not in workspace
    assert "querySelector('[data-cli-output]')" in script
    assert '.pty-live-tag' in html
    assert '"pty_status"' in __import__("inspect").getsource(main.HubState.public_slot)


def test_cli_composer_enter_routing_and_node_smoke():
    html = (Path(__file__).resolve().parents[1] / "master" / "static" / "index.html").read_text()
    script = html.split('<script>', 1)[1].split('</script>', 1)[0]
    assert 'function selectedCliTargets()' in script
    assert 'function syncCliComposerHint()' in script
    assert "selectedCliTargets().length){e.currentTarget.form.requestSubmit" in script
    assert "plan.click();return" in script
    form = html.split('id="cliBroadcastForm"', 1)[1].split('</form>', 1)[0]
    assert 'id="cliBroadcastStatus"' not in form.split('class="cli-broadcast-head"', 1)[1].split('</div>', 1)[0]
    smoke = r'''
const fs=require('fs'); const html=fs.readFileSync('master/static/index.html','utf8');
const line=html.split("$('#cliBroadcastInput').onkeydown=e=>",2)[1].split('\n',1)[0];
let handler, targets=0, planClicks=0, submits=0, plan={disabled:false}, status={classList:{remove(){},add(){}},textContent:''};
function selectedCliTargets(){return Array(targets).fill('node')}
function $(sel){if(sel==='#cliPlanBtn') return {...plan,click(){planClicks++}}; if(sel==='#cliBroadcastStatus') return status; return null}
eval('handler=e=>'+line);
const form={requestSubmit(){submits++},querySelector(){return {}}};
handler({isComposing:false,keyCode:13,key:'Enter',shiftKey:false,currentTarget:{form},preventDefault(){}});
if(planClicks!==1||submits!==0) throw Error('zero-target Enter did not click cliPlanBtn');
targets=1; handler({isComposing:false,keyCode:13,key:'Enter',shiftKey:false,currentTarget:{form},preventDefault(){}});
if(planClicks!==1||submits!==1) throw Error('selected-target Enter did not requestSubmit');
handler({isComposing:true,keyCode:229,key:'Enter',shiftKey:false,currentTarget:{form},preventDefault(){throw Error('IME prevented')}});
''';
    subprocess.run(["node", "-e", smoke], check=True, cwd=Path(__file__).resolve().parents[1])


def test_terminal_status_preserves_raw_ansi_and_public_context(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "pty-raw.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    monkeypatch.setattr(main, "state", main.HubState())
    slot = {"slot_id": "raw-node", "device_id": "raw-device", "status": "idle", "capabilities": ["pty"],
            "effective_backends": [], "workspace": str(tmp_path)}
    main.state.slots["raw-node"] = slot
    main.state.pty_states["raw-node"] = {"status": "running", "session_id": "sid", "cwd": str(tmp_path), "branch": "feature/raw"}
    main.state.pty_buffers["raw-node"] = "green text".encode()
    main.state.pty_raw_buffers["raw-node"] = b"\x1b[32mgreen text\x1b[0m"
    with TestClient(main.app) as client:
        client.headers.update({"Authorization": "Bearer admin"})
        payload = client.get("/api/slots/raw-node/pty/status").json()
        assert payload["buffered_raw"] == "\x1b[32mgreen text\x1b[0m"
        assert payload["buffered_output"] == "green text"
    public = main.state.public_slot(slot)
    assert public["pty_status"]["cwd"] == str(tmp_path)
    assert public["pty_status"]["branch"] == "feature/raw"


def test_xterm_vendor_assets_are_served():
    with TestClient(main.app) as client:
        for asset in ("xterm.css", "xterm.js", "xterm-addon-fit.js"):
            response = client.get(f"/static/vendor/{asset}")
            assert response.status_code == 200
            assert response.content


def test_cli_hub_xterm_contract():
    html = (Path(__file__).resolve().parents[1] / "master" / "static" / "index.html").read_text()
    for needle in (
        '<link rel="stylesheet" href="/static/vendor/xterm.css">',
        '<script src="/static/vendor/xterm.js"></script>',
        '<script src="/static/vendor/xterm-addon-fit.js"></script>',
        "window.Terminal", "FitAddon", "ResizeObserver", "pty/resize", "真终端", "精简文字",
        "data-cli-key", "data-cli-input", "rows=\"2\"", "cli-branch", "cli-template-popover",
        "检查当前测试失败原因并修复", "总结当前改动并说明风险", "继续完成上一步任务",
    ):
        assert needle in html


def test_worker_git_diff_rpc_and_workspace_boundary(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "--allow-empty", "-qm", "init"], cwd=tmp_path, check=True)
    tracked = tmp_path / "tracked.txt"
    tracked.write_text("before\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "tracked"], cwd=tmp_path, check=True)
    tracked.write_text("after\n", encoding="utf-8")

    async def run():
        worker = WorkerClient(workspace=tmp_path)
        events = []
        async def send(event):
            events.append(event)
        worker.send = send
        await worker.handle({"type": "git_diff_req", "request_id": "diff-1", "cwd": str(tmp_path)})
        assert events[-1]["ok"] and events[-1]["is_git"]
        assert events[-1]["branch"]
        assert events[-1]["files"][0]["path"] == "tracked.txt"
        assert "after" in events[-1]["diff"]
        await worker.handle({"type": "git_diff_req", "request_id": "diff-2", "cwd": ".."})
        assert not events[-1]["ok"] and "escapes" in events[-1]["error"]
    asyncio.run(run())


def test_master_diff_capability_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "diff.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    monkeypatch.setattr(main, "state", main.HubState())
    main.state.slots["no-diff"] = {"slot_id": "no-diff", "status": "idle", "ws": object(),
                                    "capabilities": ["pty"], "workspace": str(tmp_path)}
    with TestClient(main.app) as client:
        client.headers.update({"Authorization": "Bearer admin"})
        response = client.get("/api/slots/no-diff/pty/diff?session_id=sid")
        assert response.status_code == 409
        assert "实时 Diff" in response.text


def test_worker_worktree_merge_clean_and_conflict_abort(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "--allow-empty", "-qm", "init"], cwd=repo, check=True)
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "shared.txt"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "base"], cwd=repo, check=True)
    worktree = tmp_path / ".agent_worktrees" / "pty-merge"
    worktree.parent.mkdir()
    subprocess.run(["git", "worktree", "add", "-b", "agent/pty-merge", str(worktree)], cwd=repo, check=True,
                   stdout=subprocess.DEVNULL)
    (worktree / "new.txt").write_text("new\n", encoding="utf-8")
    subprocess.run(["git", "add", "new.txt"], cwd=worktree, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "feature"], cwd=worktree, check=True)

    async def run():
        worker = WorkerClient(workspace=tmp_path)
        events = []
        async def send(event):
            events.append(event)
        worker.send = send
        await worker.handle({"type": "worktree_merge_req", "request_id": "merge-1",
                             "cwd": str(worktree), "branch": "agent/pty-merge"})
        assert events[-1]["ok"]
        # The merge is --no-commit, so abort it before creating a conflict case.
        subprocess.run(["git", "merge", "--abort"], cwd=repo, check=True)
        (repo / "shared.txt").write_text("main\n", encoding="utf-8")
        subprocess.run(["git", "add", "shared.txt"], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                        "commit", "-qm", "main-change"], cwd=repo, check=True)
        (worktree / "shared.txt").write_text("feature\n", encoding="utf-8")
        subprocess.run(["git", "add", "shared.txt"], cwd=worktree, check=True)
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                        "commit", "-qm", "feature-change"], cwd=worktree, check=True)
        await worker.handle({"type": "worktree_merge_req", "request_id": "merge-2",
                             "cwd": str(worktree), "branch": "agent/pty-merge"})
        assert not events[-1]["ok"] and events[-1]["status"] == 409
        assert events[-1]["conflict_files"] == ["shared.txt"]
        assert not subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout.strip()
    asyncio.run(run())


def test_cli_diff_drawer_contract():
    html = (Path(__file__).resolve().parents[1] / "master" / "static" / "index.html").read_text()
    for needle in ("id=\"cliDiffDrawer\"", "data-cli-diff", "data-diff-merge", "data-diff-cleanup",
                   "发回此 CLI 返工", "加入待发草稿", "diff-hunk", "diff-add", "diff-del"):
        assert needle in html


def test_worker_concurrent_worktrees_and_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MAX_PTY_PER_SLOT", "2")
    argv = [sys.executable, "-u", "-c", "input()"]
    monkeypatch.setattr(pty_manager, "commands", lambda: {"cli:codex": argv})
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "--allow-empty", "-qm", "init"], cwd=tmp_path, check=True)

    async def run():
        worker = WorkerClient(workspace=tmp_path)
        events = []

        async def send(event):
            events.append(event)

        worker.send = send
        try:
            for sid in ("one", "one", "two", "three"):
                await worker.handle(dict(type="pty_start", session_id=sid, backend="cli:codex",
                                         subdir="", use_worktree=True))
            assert set(worker.pty.sessions) == {"one", "two"}
            assert events[1]["error"] and events[1]["status"] == "running"
            assert events[-1]["session_id"] == "three" and events[-1]["status"] == "failed"
            for sid in worker.pty.sessions:
                info = worker.pty.status(sid)
                assert info["branch"] == f"agent/pty-{sid}"
                assert Path(info["cwd"]).name == f"pty-{sid}"
        finally:
            await worker.stop()

    asyncio.run(run())


def test_multiple_terminal_routes_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MAX_PTY_PER_SLOT", "2")
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "multi.db"))
    monkeypatch.setattr(main, "HUB_TOKEN", "admin")
    hub = main.HubState()
    monkeypatch.setattr(main, "state", hub)
    url = "/api/slots/node/pty/"
    with TestClient(main.app) as client:
        assert client.get("/api/pty/sessions").status_code == 401
        client.headers.update({"Authorization": "Bearer admin"})
        with client.websocket_connect("/ws/worker") as worker:
            worker.send_json(dict(type="register", device_id="node", slot_id="node", capabilities=["pty"],
                                  agent_backends=[dict(id="cli:codex", available=True, installed=True)]))
            assert worker.receive_json()["type"] == "registered"
            with client.websocket_connect("/ws/dashboard") as dash:
                assert dash.receive_json()["type"] == "snapshot"

                def emit(sid, kind="pty_state", **fields):
                    worker.send_json(dict(type=kind, session_id=sid, **fields))
                    assert dash.receive_json()["session_id"] == sid

                def start():
                    sid = client.post(url + "start", json={}).json()["session_id"]
                    assert worker.receive_json()["session_id"] == sid
                    return sid

                a, b = start(), start()
                assert client.post(url + "start", json={}).status_code == 409
                for sid in (a, b):
                    emit(sid, status="running", cwd="/tmp/" + sid, branch="agent/" + sid, transport="pty")
                assert hub.public_slot(hub.slots["node"])["pty_status"]["active_count"] == 2
                for sid in (b, a):
                    emit(sid, "pty_output", data="\x1b[32m" + sid, text=sid)
                    data = client.get(url + "status", params={"session_id": sid}).json()
                    assert data["buffered_output"] == sid and data["seq"] == 2
                    assert client.post(url + "input", json=dict(session_id=sid, data="x")).is_success
                    assert worker.receive_json()["session_id"] == sid
                assert client.get(url + "status").json()["buffered_output"] == b
                assert client.post(url + "resize", json=dict(session_id=a, cols=80, rows=25)).is_success
                assert worker.receive_json()["session_id"] == a
                assert client.post(url + "stop", json=dict(session_id=b)).is_success
                assert worker.receive_json()["session_id"] == b
                emit(b, status="stopped", exit_code=0)
                assert hub.public_slot(hub.slots["node"])["pty_status"]["active_count"] == 1
                assert client.post(url + "input", json=dict(data="x")).is_success
                assert worker.receive_json()["session_id"] == a
                assert client.post(url + "input", json=dict(session_id=b, data="x")).status_code == 409
                hub.pty_flush_at["node", a] -= 2.1
                emit(a, "pty_output", data=" more")
                assert hub.db.get_pty_session(a)["output_text"] == a + " more"
                emit(a, "pty_output", data=" tail")
                assert hub.db.get_pty_session(a)["output_text"] == a + " more"
                c = start()
        for sid in (a, c):
            assert hub.db.get_pty_session(sid)["error"] == "Worker 已断开"
        hub.db.upsert_pty_session(dict(slot_id="other", session_id="stale", status="running"))
        monkeypatch.setattr(main, "state", main.HubState())
        rows = client.get(url + "sessions").json()["sessions"]
        assert {r["session_id"] for r in rows} == {a, b, c}
        assert all("output_raw" not in r and "output_text" not in r for r in rows)
        rows = client.get("/api/pty/sessions").json()["sessions"]
        assert {r["session_id"] for r in rows} == {a, b, c, "stale"}
        assert all(r["status"] == "stopped" for r in rows)
        assert client.get(url + "status", params={"session_id": "stale"}).status_code == 404
        assert client.get(url + "status").json()["pty_state"]["session_id"] == c
        data = client.get(url + "status", params={"session_id": a}).json()
        assert data["buffered_output"] == a + " more tail"
        assert data["buffered_raw"] == "\x1b[32m" + a + " more tail"
        assert data["pty_state"]["branch"] == "agent/" + a
        assert data["pty_state"]["cwd"] == "/tmp/" + a


def test_pty_db_output_limits_and_metadata_update(tmp_path):
    db = main.Database(tmp_path / "history.db")
    info = dict(slot_id="node", session_id="sid", status="running")
    db.upsert_pty_session(info, "a" + "界" * 65536, "b" + "x" * 131072)
    db.upsert_pty_session(dict(info, status="stopped"))
    record = db.get_pty_session("sid")
    assert record["status"] == "stopped"
    assert record["output_text"] == "界" * 65536
    assert record["output_raw"] == "x" * 131072


def test_cli_waiting_and_layout_contract():
    html = (Path(__file__).resolve().parents[1] / "master/static/index.html").read_text()
    for needle in (
        ".cli-card.needs-input", "cli-needs-dot", "待确认", "需要确认",
        r"\(y\/n\)", r"\[y\/n\]", "是否允许", "press enter", "t.output.slice(-600)",
        "clearTimeout(t.needsTimer)", "},1500)", "t.needsReason", "t.needsInput",
        "Notification.permission==='granted'", "!t.notified.has(t.needsSig)",
        "t.notified.add(t.needsSig)", "state.approvals.length+waiting.length",
        "$('#approvalInbox')", "data-pty-jump", "focusWaiting(", "去处理",
        ".cli-resizer", "--cli-drawer-width", "splitter.onpointerup",
        "Math.max(320,Math.min(720", "sendPtyResize(t,true)",
        "localStorage.setItem('agentWorkbenchDrawerWidth'", "localStorage.setItem('agentWorkbenchCliCols'",
        "function renderDuoSide("
    ):
        assert needle in html
    for value in ("auto", "1", "2", "3"):
        assert f'data-cli-cols="{value}"' in html



def test_duo_render_node_smoke():
    html = (Path(__file__).resolve().parents[1] / "master/static/index.html").read_text()
    start = html.index("  function renderDuo(){")
    end = html.index("\n  let duoLoadTicket", start)
    render = html[start:end].strip()
    script = """
const state={globalMode:'desktop',viewMode:'duo',duo:{sourceId:'source',targetIds:[],events:[]},slots:new Map(),masterChats:[],pipelines:[],localEvents:[]};
const $=()=>null; const esc=x=>String(x); const fmtTime=x=>x;
const renderDuoSelects=()=>{}; const renderDuoTargets=()=>{}; const refreshDuoCodexStatus=()=>{};
const collectDuoEvents=()=>[]; const renderDuoSide=()=>{};
%s
renderDuo();
""" % render
    subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)

def test_cli_preview_and_history_contract():
    html = (Path(__file__).resolve().parents[1] / "master/static/index.html").read_text()
    for needle in (
        'id="cliPreviewDrawer"', 'id="cliPreviewFrame"', 'referrerpolicy="no-referrer"',
        'sandbox="allow-same-origin allow-scripts allow-forms"', "new URL(value)",
        "url.protocol==='http:'||url.protocol==='https:'", "try{doc=frame.contentDocument}catch",
        "跨域页面受浏览器安全策略限制", "2px solid #2563eb", "el.outerHTML.slice(0,400)",
        "t.draft=input.value", 'id="cliHistoryModal"', "/api/pty/sessions?limit=30",
        "terminalUrl(row,'status?session_id='+encodeURIComponent(row.session_id))",
        "stripAnsi(data.buffered_output||data.buffered_raw)", "查看回放",
    ):
        assert needle in html


def test_starry_white_batch_a_contract():
    html = Path('master/static/index.html').read_text()
    assert '<div class="agent-row' in html and 'function slotPrimaryApp' in html and 'function jumpToCliSlot' in html
    assert '待确认' in html and '外部 MCP 接管' in html and 'offlineAgentsGroup' in html
    assert '<button type="button" class="agent-row' not in html


def test_starry_white_batch_b_contract():
    html = Path('master/static/index.html').read_text()
    for needle in ('id="commandPalette"','id="commandPaletteBtn"','id="commandPaletteInput"','id="commandPaletteList"','id="globalToast"','duo-target-actions','看画面','进终端','data-duo-remote','data-duo-cli','body.remote-mode .app-shell','body.cli-mode .app-shell'):
        assert needle in html
    assert "alert('暂无可用 CLI')" not in html
    script = html.split('<script>',1)[1].split('</script>',1)[0]
    assert 'function filterCommandItems' in script and 'function buildCommandItems' in script
    assert 'rv=$("#remoteView");if(rv)rv.hidden=true' in script
    assert '<div id="pipelineBody" class="pipeline-list" hidden>' in html
    assert 'renderPipelines();' in script
    assert 'border:0' in html and 'flex:0 0 auto' in html
    if shutil.which('node'):
        subprocess.run(['node','--check','/dev/stdin'],input=script,text=True,check=True)

def test_command_palette_and_agent_runtime_contract():
    html = Path('master/static/index.html').read_text()
    assert html.index('id="commandPalette"') < html.index('function initCommandPalette')
    assert html.index('id="globalToast"') < html.index('function initCommandPalette')
    assert 'fiftyvh' not in html and 'class="command-palette-list"' in html
    assert 'devicesModal' not in html
    script = html.split('<script>',1)[1].split('</script>',1)[0]
    for needle in ('#cliHistoryOpen','#cliPreviewOpen','#deviceManage','#mcpManage','#providerManage'):
        assert needle in script
    render = script[script.index('function renderAgentList'):script.index('function renderPipelines', script.index('function renderAgentList'))]
    assert 's.latest' not in render and 'selectedPlannerSlot' in render
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    smoke = r'''
const fs=require('fs'),vm=require('vm'); const s=process.argv[1];
function pick(n){const i=s.indexOf('function '+n);let j=s.indexOf('\n  function ',i+10);if(j<0)j=s.length;return s.slice(i,j)}
const ctx={esc:x=>String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])), state:{slots:new Map(),pipelines:new Map(),selectedSlotId:'',selectedPlannerSlot:'p',duo:{targetIds:['<x>']}}, ptyMap:new Map(), localStorage:{getItem:()=>null}, backendLabel:x=>x||'', duoStatus:()=>['ok','在线',''], duoSlotLog:()=>[], fmtTime:x=>x, selectSlot:()=>{}, openSlotDetail:()=>{}, jumpToCliSlot:()=>{}, api:()=>{}, document:{querySelectorAll:()=>[]}};
ctx.slotPrimaryApp=slot=>slot.slot_id.includes('gemini')?'gemini':slot.slot_id.includes('codex')?'codex':'antigravity';
ctx.filterCommandItems=eval('('+pick('filterCommandItems').replace('function filterCommandItems','function')+')');
vm.createContext(ctx); vm.runInContext(pick('renderDuoTargets'),ctx); vm.runInContext(pick('renderAgentList'),ctx);
if(ctx.slotPrimaryApp({slot_id:'mac-gemini'})!=='gemini'||ctx.slotPrimaryApp({slot_id:'mac-codex'})!=='codex'||ctx.slotPrimaryApp({slot_id:'mac-antigravity'})!=='antigravity') throw Error('apps');
let a=[{label:'项目 文件夹',group:'项目文件夹',keywords:'Project 文件夹'}]; if(ctx.filterCommandItems(a,'PROJECT 文件夹').length!==1||ctx.filterCommandItems(a,'').length!==1) throw Error('filter');
let box={innerHTML:''},count={};ctx.$=q=>q==='#duoTargetsList'?box:q==='#duoTargetCount'?count:null;ctx.state.slots.set('<x>',{slot_id:'<x>',status:'idle'});ctx.renderDuoTargets();if(!box.innerHTML.includes('data-duo-remote')||!box.innerHTML.includes('data-duo-cli')||!box.innerHTML.includes('&lt;x&gt;'))throw Error('duo');
'''
    subprocess.run(['node','-e',smoke,script],check=True)
