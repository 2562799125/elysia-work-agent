"""SQLite persistence for pipelines, subtasks, logs and review decisions."""
from __future__ import annotations
import json, os, sqlite3, threading, time, uuid
from pathlib import Path
from typing import Any, Iterable

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "master.db"
def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value

class Database:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        raw = path or os.getenv("DB_PATH") or os.getenv("MASTER_DB") or DEFAULT_PATH
        self.path = Path(raw).expanduser(); self.path.parent.mkdir(parents=True, exist_ok=True); self._lock = threading.RLock(); self.init()
    def _connect(self):
        c = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False); c.row_factory = sqlite3.Row; c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA foreign_keys=ON"); return c
    def init(self):
        with self._lock, self._connect() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS pipelines (pipeline_id TEXT PRIMARY KEY, requirement TEXT NOT NULL, repo_path TEXT NOT NULL, test_command TEXT NOT NULL DEFAULT '', max_rounds INTEGER NOT NULL DEFAULT 3, status TEXT NOT NULL DEFAULT 'queued', planner_slot TEXT, plan_json TEXT, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_pipelines_created ON pipelines(created_at DESC);
            CREATE TABLE IF NOT EXISTS subtasks (subtask_id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id) ON DELETE CASCADE, title TEXT NOT NULL, files_json TEXT NOT NULL DEFAULT '[]', acceptance TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'coder', status TEXT NOT NULL DEFAULT 'queued', round INTEGER NOT NULL DEFAULT 0, assigned_slot TEXT, workdir TEXT, command TEXT, test_output TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_subtasks_pipeline ON subtasks(pipeline_id, created_at);
            CREATE TABLE IF NOT EXISTS pipeline_logs (log_id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id TEXT, subtask_id TEXT, slot_id TEXT, stream TEXT NOT NULL DEFAULT 'stdout', line TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_pipeline_logs_lookup ON pipeline_logs(pipeline_id, subtask_id, log_id);
            CREATE TABLE IF NOT EXISTS reviews (review_id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id TEXT NOT NULL REFERENCES pipelines(pipeline_id) ON DELETE CASCADE, subtask_id TEXT REFERENCES subtasks(subtask_id) ON DELETE CASCADE, round INTEGER NOT NULL DEFAULT 0, decision TEXT NOT NULL, feedback TEXT NOT NULL DEFAULT '', raw TEXT, created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_reviews_subtask ON reviews(subtask_id, round);
            CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, slot_id TEXT NOT NULL, subdir TEXT NOT NULL DEFAULT '', command TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', exit_code INTEGER, created_at REAL NOT NULL, started_at REAL, finished_at REAL, duration_ms INTEGER, error TEXT);
            CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
            ''')
    @staticmethod
    def _decode(row):
        if row is None: return None
        row = dict(row)
        if 'files_json' in row:
            try: row['files'] = json.loads(row.pop('files_json'))
            except Exception: row['files'] = []
        if row.get('plan_json'):
            try: row['plan'] = json.loads(row['plan_json'])
            except Exception: row['plan'] = row['plan_json']
        return row
    def create_pipeline(self, requirement, repo_path=None, test_command='', max_rounds=3, pipeline_id=None):
        if isinstance(requirement, dict):
            data = requirement; pipeline_id = data.get('pipeline_id') or pipeline_id; repo_path = data.get('repo_path', ''); test_command = data.get('test_command', ''); max_rounds = data.get('max_rounds', 3); requirement = data.get('requirement', data.get('description', ''))
        pid = pipeline_id or uuid.uuid4().hex; now = time.time()
        with self._lock, self._connect() as c: c.execute("INSERT INTO pipelines VALUES (?,?,?,?,?,'queued',NULL,NULL,NULL,?,?)", (pid, requirement, repo_path, test_command, max(0,int(max_rounds)), now, now))
        return pid
    def get_pipeline(self, pipeline_id, include_subtasks=True):
        with self._lock, self._connect() as c:
            row = self._decode(c.execute("SELECT * FROM pipelines WHERE pipeline_id=?",(pipeline_id,)).fetchone())
            if row and include_subtasks:
                row['subtasks'] = [self._decode(x) for x in c.execute("SELECT * FROM subtasks WHERE pipeline_id=? ORDER BY created_at",(pipeline_id,)).fetchall()]
                row['reviews'] = [dict(x) for x in c.execute("SELECT * FROM reviews WHERE pipeline_id=? ORDER BY review_id",(pipeline_id,)).fetchall()]
            return row
    def list_pipelines(self, limit=100):
        with self._lock, self._connect() as c: return [self._decode(x) for x in c.execute("SELECT * FROM pipelines ORDER BY created_at DESC LIMIT ?",(max(1,min(int(limit),1000)),)).fetchall()]
    def update_pipeline(self, pipeline_id, **fields):
        if isinstance(pipeline_id, dict):
            data = pipeline_id; pipeline_id = data.get('pipeline_id'); fields = {**data, **fields}; fields.pop('pipeline_id', None)
        allowed={'requirement','repo_path','test_command','max_rounds','status','planner_slot','plan_json','error'}; vals={k:(_json(v) if k=='plan_json' and not isinstance(v,str) else v) for k,v in fields.items() if k in allowed}; vals['updated_at']=time.time()
        with self._lock, self._connect() as c: c.execute(f"UPDATE pipelines SET {', '.join(k+'=?' for k in vals)} WHERE pipeline_id=?", [*vals.values(),pipeline_id])
        return self.get_pipeline(pipeline_id,False)
    def create_subtask(self,pipeline_id,title=None,files=None,acceptance='',role='coder',subtask_id=None):
        if isinstance(pipeline_id, dict):
            data = pipeline_id; subtask_id = data.get('subtask_id') or subtask_id; title = data.get('title', ''); files = data.get('files', files); acceptance = data.get('acceptance', acceptance); role = data.get('role', role); pipeline_id = data.get('pipeline_id')
        sid=subtask_id or uuid.uuid4().hex; now=time.time()
        with self._lock, self._connect() as c: c.execute("INSERT INTO subtasks VALUES (?,?,?,?,? ,?,'queued',0,NULL,NULL,NULL,NULL,?,?)",(sid,pipeline_id,title,_json(list(files or [])),acceptance,role,now,now))
        return sid
    def get_subtask(self, sid):
        with self._lock, self._connect() as c: return self._decode(c.execute("SELECT * FROM subtasks WHERE subtask_id=?",(sid,)).fetchone())
    def list_subtasks(self,pipeline_id):
        with self._lock, self._connect() as c: return [self._decode(x) for x in c.execute("SELECT * FROM subtasks WHERE pipeline_id=? ORDER BY created_at",(pipeline_id,)).fetchall()]
    def update_subtask(self,sid,**fields):
        if isinstance(sid, dict):
            data = sid; sid = data.get('subtask_id'); fields = {**data, **fields}; fields.pop('subtask_id', None); fields.pop('pipeline_id', None)
        allowed={'title','files_json','acceptance','role','status','round','assigned_slot','workdir','command','test_output'}; vals={k:(_json(v) if k=='files_json' and not isinstance(v,str) else v) for k,v in fields.items() if k in allowed}; vals['updated_at']=time.time()
        with self._lock, self._connect() as c: c.execute(f"UPDATE subtasks SET {', '.join(k+'=?' for k in vals)} WHERE subtask_id=?",[*vals.values(),sid])
        return self.get_subtask(sid)
    def append_log(self,pipeline_id=None,subtask_id=None,slot_id=None,stream='stdout',line=''):
        with self._lock, self._connect() as c: return c.execute("INSERT INTO pipeline_logs(pipeline_id,subtask_id,slot_id,stream,line,created_at) VALUES(?,?,?,?,?,?)",(pipeline_id,subtask_id,slot_id,stream,str(line),time.time())).lastrowid
    def get_logs(self,pipeline_id=None,subtask_id=None,limit=5000):
        clauses=[]; args=[]
        if pipeline_id is not None: clauses.append('pipeline_id=?'); args.append(pipeline_id)
        if subtask_id is not None: clauses.append('subtask_id=?'); args.append(subtask_id)
        where=' WHERE '+ ' AND '.join(clauses) if clauses else ''
        with self._lock, self._connect() as c: return [dict(x) for x in c.execute(f"SELECT * FROM pipeline_logs{where} ORDER BY log_id LIMIT ?",[*args,max(1,int(limit))]).fetchall()]
    list_logs = get_logs
    list_pipeline_logs = get_logs
    def add_review(self,pipeline_id,subtask_id=None,round=0,decision='REJECT',feedback='',raw=None):
        if isinstance(pipeline_id, dict):
            data = pipeline_id; subtask_id = data.get('subtask_id'); round = data.get('round', data.get('attempt', 0)); decision = data.get('decision', decision); feedback = data.get('feedback', feedback); raw = data.get('raw', raw); pipeline_id = data.get('pipeline_id')
        with self._lock, self._connect() as c: return c.execute("INSERT INTO reviews(pipeline_id,subtask_id,round,decision,feedback,raw,created_at) VALUES(?,?,?,?,?,?,?)",(pipeline_id,subtask_id,round,decision,feedback,_json(raw) if raw is not None else None,time.time())).lastrowid
    def list_reviews(self,pipeline_id=None,subtask_id=None):
        clauses=[]; args=[]
        if pipeline_id is not None: clauses.append('pipeline_id=?'); args.append(pipeline_id)
        if subtask_id is not None: clauses.append('subtask_id=?'); args.append(subtask_id)
        where=' WHERE '+ ' AND '.join(clauses) if clauses else ''
        with self._lock, self._connect() as c: return [dict(x) for x in c.execute(f"SELECT * FROM reviews{where} ORDER BY review_id",args).fetchall()]
    def create_task(self,slot_id,command,subdir='',task_id=None,status='queued'):
        tid=task_id or uuid.uuid4().hex; now=time.time(); started=now if status in {'running','busy'} else None
        with self._lock, self._connect() as c: c.execute("INSERT INTO tasks(task_id,slot_id,subdir,command,status,created_at,started_at) VALUES(?,?,?,?,?,?,?)",(tid,slot_id,subdir,command,status,now,started))
        return tid
    def get_task(self,tid):
        with self._lock, self._connect() as c:
            x=c.execute("SELECT * FROM tasks WHERE task_id=?",(tid,)).fetchone(); return dict(x) if x else None
    def list_tasks(self,limit=100):
        with self._lock, self._connect() as c: return [dict(x) for x in c.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?",(max(1,min(int(limit),1000)),)).fetchall()]
    def update_task(self,tid,**fields):
        allowed={'status','exit_code','started_at','finished_at','duration_ms','error'}; vals={k:v for k,v in fields.items() if k in allowed}
        if 'finished_at' in vals and 'duration_ms' not in vals:
            old=self.get_task(tid)
            if old and old.get('started_at'): vals['duration_ms']=max(0,int((float(vals['finished_at'])-float(old['started_at']))*1000))
        if vals:
            with self._lock, self._connect() as c: c.execute(f"UPDATE tasks SET {', '.join(k+'=?' for k in vals)} WHERE task_id=?",[*vals.values(),tid])
        return self.get_task(tid)
