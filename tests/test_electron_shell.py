import json, os, re, subprocess
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
def test_package():
    d=json.loads((ROOT/'desktop/package.json').read_text()); assert d['main']=='main.js'; assert 'electron' in d['devDependencies']
def test_node_checks():
    for f in ('main.js','preload.js'): subprocess.run(['node','--check',str(ROOT/'desktop'/f)],check=True)
def test_security_contract():
    s=(ROOT/'desktop/main.js').read_text(); p=(ROOT/'desktop/preload.js').read_text(); all_s=s+p
    assert 'contextIsolation: true' in all_s and 'nodeIntegration: false' in all_s and 'sandbox: true' in all_s
    assert 'isAllowedSender' in s and 'requestSingleInstanceLock' in s and 'shell: false' in s
    assert not re.search(r'console\.log\([^)]*HUB_TOKEN', s)
def test_gitignore():
    s=(ROOT/'.gitignore').read_text(); assert 'desktop/node_modules/' in s and 'desktop/dist/' in s
def test_launcher():
    p=ROOT/'启动桌面端.command'; assert p.exists() and os.access(p,os.X_OK)
def test_html_hook():
    s=(ROOT/'master/static/index.html').read_text(); assert 'window.electronAPI.getHubToken' in s and '!state.token' in s
    scripts=re.findall(r'<script(?:[^>]*)>(.*?)</script>',s,re.S); subprocess.run(['node','--check'],input=scripts[-1],text=True,check=True)
