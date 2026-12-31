import re
from pathlib import Path
from master.main import _tailscale_target_ok, HubState

def test_tailscale_target_ok():
    assert all(_tailscale_target_ok(x) for x in ('100.109.181.77','192.168.1.5','123456789'))
    assert not any(_tailscale_target_ok(x) for x in ('evil.com','1.2.3.4;id','javascript:alert(1)','8.8.8.8'))

def test_public_slot_tailscale_only():
    s=HubState()
    assert s.public_slot({'slot_id':'x','peer_host':'100.64.1.2'})['tailscale_ip']=='100.64.1.2'
    assert s.public_slot({'slot_id':'x','peer_host':'8.8.8.8'})['tailscale_ip']==''

def test_index_contract():
    text=Path('master/static/index.html').read_text()
    for x in ('data-global-mode="remote"','#remoteView','remotePeersGrid','remoteAddForm','agentWorkbenchRemotePeers'):
        assert x in text
    remote=text.split('id="remoteView"',1)[1].split('</div>',1)[0]
    assert not re.search(r'(password|token)', remote, re.I)
    assert "body.remote-mode .app-shell{grid-template-columns:minmax(0,1fr)}" in text

def test_tailscale_ping_parsing(monkeypatch):
    import master.main as m
    class R: stdout='pong via 100.64.1.2:41641 in 12.3ms'; stderr=''
    monkeypatch.setattr(m, '_find_tailscale_cli', lambda: '/bin/tailscale')
    monkeypatch.setattr(m.subprocess, 'run', lambda *a, **k: R())
    assert m._tailscale_ping('100.64.1.3') == {'latency_ms': 12, 'route':'direct', 'direct':True}

def test_tailscale_status_map_strips_sensitive_fields(monkeypatch):
    import master.main as m
    class R: stdout='{"Peer":{"x":{"TailscaleIPs":["100.64.1.2"],"Online":true,"HostName":"pc","APIKey":"secret","User":"u"}}}'; stderr=''
    monkeypatch.setattr(m, '_find_tailscale_cli', lambda: '/bin/tailscale'); monkeypatch.setattr(m.subprocess,'run',lambda *a,**k:R())
    out=m._tailscale_status_map(); assert 'APIKey' not in out['100.64.1.2']; assert out['100.64.1.2']['host_name']=='pc'

def test_remote_info_filters_mac_and_includes_offline_windows(monkeypatch):
    import master.main as m
    monkeypatch.setattr(m, '_tailscale_status_map', lambda: {}); monkeypatch.setattr(m, '_cached_tailscale_ip', lambda:'100.64.1.1')
    monkeypatch.setattr(m.state, 'slots', {'a': {'slot_id':'win-off','host_name':'Windows Lab','status':'offline','tailscale_ip':'100.64.1.2'}, 'b': {'slot_id':'mac','host_name':'Mac','status':'offline','tailscale_ip':'100.64.1.3'}})
    import asyncio
    out=asyncio.run(m.remote_info()); assert any(x['slot_id']=='win-off' for x in out['peers']); assert not any(x['slot_id']=='mac' for x in out['peers'])

def test_remote_probe_validates_and_returns_latency(monkeypatch):
    import master.main as m
    from fastapi.testclient import TestClient
    monkeypatch.setattr(m, 'HUB_TOKEN', 'test-token'); monkeypatch.setattr(m, '_tailscale_ping', lambda ip:{'latency_ms':5,'route':'direct','direct':True})
    async def fake_open(*a,**k):
        class W:
            def close(self): pass
            async def wait_closed(self): pass
        return object(),W()
    monkeypatch.setattr(m.asyncio, 'open_connection', fake_open)
    with TestClient(m.app, headers={'Authorization':'Bearer test-token'}) as c:
        r=c.get('/api/remote/probe?host=100.64.1.2&port=21118'); assert r.status_code==200; assert r.json()['latency_ms']==5

def test_remote_ui_wiring_contract():
    text=Path('master/static/index.html').read_text();
    for x in ('#openRustDesk','#probeAllRemote','#copyMobileUrl','#remoteAddForm','data-remote-id','data-probe-remote','data-remove-remote','agentWorkbenchRemoteMeta','自适应窗口'): assert x in text
    assert text.count('async function openRustDeskTarget(')==1
    import subprocess
    script=text.split('<script>',1)[1].split('</script>',1)[0]
    p=Path('/tmp/remote-inline.js'); p.write_text(script); assert subprocess.run(['node','--check',str(p)],capture_output=True).returncode==0
