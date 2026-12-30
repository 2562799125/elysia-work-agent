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
