from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from master import main
from master.db import Database

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "test.db")); monkeypatch.setattr(main, "HUB_TOKEN", "admin"); monkeypatch.setattr(main, "state", main.HubState())
    with TestClient(main.app, headers={"Authorization": "Bearer admin"}) as app: yield app

def register(client, slot, device, role="general", backend=""):
    ws = client.websocket_connect("/ws/worker", headers={"Authorization": "Bearer admin"}); ws.__enter__()
    ws.send_json({"type":"register","slot_id":slot,"device_id":device,"role":role,"agent_backend":backend,"worker_version":"2","host_name":"host","capabilities":["command"],"plugin_versions":{},"agent_backends":[{"id":"api"}]})
    assert ws.receive_json()["type"] == "registered"; return ws

def test_node_bindings_atomic_default(tmp_path):
    db=Database(tmp_path/"bindings.db"); db.upsert_node_binding("planner-one", role="planner", is_default_planner=True); db.upsert_node_binding("planner-two", role="reviewer", is_default_planner=True)
    assert db.get_default_planner_slot()=="planner-two"; assert db.get_node_binding("planner-one")["is_default_planner"]==0
    assert [x["slot_id"] for x in db.list_node_bindings()]==["planner-one","planner-two"]

def test_bindings_api_validation_and_remote_command(client):
    for p in ({"slot_id":"bad space","role":"planner"},{"slot_id":"valid","role":"planner","backend":"bad"},{"slot_id":"coder","role":"coder","set_default_planner":True},{"slot_id":"escape","role":"planner","subdir":"../escape"}): assert client.post("/api/bindings",json=p).status_code==400
    r=client.post("/api/bindings",json={"slot_id":"remote-one","role":"planner","mode":"remote"}); assert r.status_code==200; d=r.json(); assert d["spawned"] is False
    assert "--master ws://" in d["remote_command"] and "--workspace <WORKSPACE_PATH>" in d["remote_command"] and "<HUB_TOKEN>" in d["remote_command"] and "admin" not in d["remote_command"]
    assert client.post("/api/bindings",json={"slot_id":"remote-one","role":"planner"}).status_code==409

def test_bindings_api_local_spawn_and_rollback(client, monkeypatch):
    calls=[]; monkeypatch.setattr(main,"_spawn_local_worker",lambda *a:calls.append(a) or object()); r=client.post("/api/bindings",json={"slot_id":"local-one","role":"reviewer","mode":"local"}); assert r.status_code==200 and r.json()["spawned"] is True and len(calls)==1; assert main.state.db.get_node_binding("local-one")
    monkeypatch.setattr(main,"_spawn_local_worker",lambda *a:(_ for _ in ()).throw(OSError("no"))); assert client.post("/api/bindings",json={"slot_id":"local-two","role":"reviewer","mode":"local"}).status_code==502; assert main.state.db.get_node_binding("local-two") is None

def test_worker_reconnect_enforces_pinned_role_backend_and_device(client):
    main.state.db.upsert_node_binding("custom-p",role="planner",backend="api")
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/ws/worker",headers={"Authorization":"Bearer wrong"}) as ws: ws.send_json({"type":"register","slot_id":"custom-p","device_id":"dev-1"})
    assert e.value.code in {4401,4403}; assert main.state.db.get_node_binding("custom-p")["device_id"]==""
    ws=register(client,"custom-p","dev-1","coder","cli:agy"); assert main.state.slots["custom-p"]["role"]=="planner"; assert main.state.slots["custom-p"]["agent_backend"]=="api"; assert main.state.db.get_node_binding("custom-p")["device_id"]=="dev-1"; ws.__exit__(None,None,None)
    with client.websocket_connect("/ws/worker",headers={"Authorization":"Bearer admin"}) as ws:
        ws.send_json({"type":"register","slot_id":"custom-p","device_id":"dev-2"})
        with pytest.raises(WebSocketDisconnect) as e: ws.receive_json()
    assert e.value.code in {4401,4403}

def test_slot_backend_persists_across_reload(client, monkeypatch):
    monkeypatch.setattr(main, "_require_backend", lambda *args: None)
    ws=register(client,"persist-s","dev-p",backend="api"); assert client.post("/api/slots/persist-s/backend",json={"backend":"api"}).status_code==200; assert main.state.db.get_node_binding("persist-s")["backend"]=="api"; assert main.HubState().db.get_node_binding("persist-s")["backend"]=="api"; ws.__exit__(None,None,None)

def test_delete_binding_protects_builtins_and_stops_local_worker(client,monkeypatch):
    for s in ("mac-antigravity","mac-codex","mac-gemini"): assert client.delete(f"/api/bindings/{s}").status_code==400
    monkeypatch.setattr(main,"_spawn_local_worker",lambda *a:object()); assert client.post("/api/bindings",json={"slot_id":"local-delete","role":"reviewer","mode":"local"}).status_code==200; stopped=[]; monkeypatch.setattr(main,"_stop_local_worker",lambda s:stopped.append(s)); assert client.delete("/api/bindings/local-delete").status_code==200; assert stopped==["local-delete"]

def test_worker_ws_url_and_start_local(monkeypatch):
    monkeypatch.setenv("MASTER_WORKER_WS","ws://127.0.0.1:8000/ws/worker"); assert main._worker_ws_url()=="ws://127.0.0.1:8000/ws/worker"; monkeypatch.delenv("MASTER_WORKER_WS",raising=False); monkeypatch.delenv("MAC_TAILSCALE_IP",raising=False); monkeypatch.setattr(main,"_cached_tailscale_ip",lambda:""); assert main._remote_ws_hint()!="ws://:8000/ws/worker"; text=Path("start_local.py").read_text(encoding="utf-8"); assert '("mac-antigravity", "planner", "cli:agy")' in text and "mac-gemini" in text


def test_bindings_ui_contract():
    import re, subprocess
    text=Path("master/static/index.html").read_text(encoding="utf-8")
    for needle in ("addAgentModal", 'data-add-role="planner"', 'data-add-role="coder"', "slotDetailRole", "slotSetDefaultPlanner", "slotDeleteBinding", "loadBindings", "bindings_updated", "includes('antigravity')?'agy'"):
        assert needle in text
    assert 'id="addAgentForm" method="dialog"' not in text
    assert '<option>cli:agy>' not in text
    assert 'data-add-role="planner" data-add-role="coder"' not in text
    assert "remote?'控画面':'开桌面'" in text
    assert "remote?'开桌面':'控画面'" not in text
    assert 'binding?.pinned_backend' not in text and 'binding?.pinned_role' not in text
    for needle in ('控画面','开桌面','同步 Worker','slotSync','slotRust','slotApp','detail-logs','agentWorkbenchOfflineOpen','input[type=checkbox]'):
        assert needle in text
    scripts=re.findall(r"<script(?:[^>]*)>(.*?)</script>",text,re.S)
    js=Path('/tmp/node_bindings_ui.js');js.write_text("\n".join(scripts),encoding='utf-8')
    assert subprocess.run(["node","--check",str(js)],capture_output=True,text=True).returncode==0
