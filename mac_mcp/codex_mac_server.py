"""Loopback-only codex-mac MCP endpoint. Run with CODEX_MAC_TOKEN set."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

VERSION = "1.0.0"
HOST = "127.0.0.1"
PAGE = 16000
MAX_BYTES = 1024 * 1024
# A trailing '?' marks optional arguments.
TOOLS = {
    "workspace_info": ("Report workspace and active job", []),
    "list_directory": ("List a page of workspace entries", ["path?", "offset?"]),
    "read_file": ("Read redacted UTF-8 text at a character offset", ["path", "offset?"]),
    "ask_codex": ("Analyze a bounded read-only source sample", ["question", "project?"]),
    "task_status": ("Get job status and result", ["job_id"]),
    "cancel_task": ("Stop a running job", ["job_id"]),
}


def schema(name):
    description, fields = TOOLS[name]
    props = {f.rstrip("?"): ({"type": "integer", "minimum": 0} if f == "offset?"
                             else {"type": "string", "minLength": 1}) for f in fields}
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": props, "additionalProperties": False,
        "required": [f for f in fields if not f.endswith("?")]}}


def safe_name(name):
    name = name.casefold()
    return (not name.startswith((".", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "auth.json"))
            and not re.search(r"credential|secret|private[_-]?key|token|password|api[_-]?key", name)
            and not name.endswith((".pem", ".key", ".p12", ".pfx", ".ppk", ".jks", ".env",
                                   ".db", ".sqlite", ".log", "mcp_config.json")))


class Workspace:
    def __init__(self, root, token):
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Invalid workspace")
        self.secrets = {token} | {v for k, v in os.environ.items()
                                  if re.search("TOKEN|SECRET|PASSWORD|API_KEY", k) and v}

    def redact(self, text):
        if re.search(r"-----BEGIN [^-]*PRIVATE KEY", text):
            return "[REDACTED]"
        for value in sorted(self.secrets, key=len, reverse=True):
            if value:
                text = text.replace(value, "[REDACTED]")
        text = re.sub(r"(?im)^.*(?:(?:token|secret|password|api[_-]?key|authorization)[\"']?\s*[:=]|bearer\s+).*$", "[REDACTED]", text)
        return re.sub(r"\b(?:sk-|gh[pousr]_|github_pat_|AKIA)[\w-]{8,}", "[REDACTED]", text)

    @contextmanager
    def opened(self, path, directory=False):
        # Walk from a directory descriptor so a concurrent symlink swap cannot
        # redirect a previously validated path. Reject hardlinked files too.
        p = Path(path)
        if p.is_absolute():
            p = p.relative_to(self.root)
        if any(not safe_name(part) or ":" in part or "\\" in part for part in p.parts):
            raise ValueError
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.root, flags | os.O_DIRECTORY)
        try:
            for i, part in enumerate(p.parts):
                mode = os.O_DIRECTORY if directory or i < len(p.parts)-1 else 0
                child = os.open(part, flags | mode, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise ValueError
            yield fd
        finally:
            os.close(fd)

    def entries(self, path):
        with self.opened(path, True) as fd, os.scandir(fd) as items:
            rows = []
            for entry in items:
                if not safe_name(entry.name) or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    kind = "directory"
                elif entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink == 1:
                    kind = "file"
                else:
                    continue
                rows.append({"name": entry.name, "type": kind})
            return sorted(rows, key=lambda row: row["name"])

    def read(self, path):
        with self.opened(path) as fd, os.fdopen(fd, "rb", closefd=False) as file:
            raw = file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES or b"\0" in raw or re.search(rb"-----BEGIN [^-]*PRIVATE KEY", raw):
            raise ValueError
        # Redact before pagination, including when the offset falls inside a secret.
        return self.redact(raw.decode("utf-8"))

    def sample(self, project, stop):
        remaining = 48000
        queue = deque([Path(".")])
        while queue and remaining and not stop.is_set():
            folder = queue.popleft()
            for row in self.entries(Path(project) / folder)[:100]:
                if stop.is_set() or not remaining:
                    return
                path = folder / row["name"]
                if row["type"] == "directory":
                    if len(path.parts) <= 2 and len(queue) < 20 and path.name not in {"node_modules", "build", "dist"}:
                        queue.append(path)
                elif path.suffix.lower() in {".py", ".js", ".ts", ".tsx", ".java", ".cs", ".go", ".rs", ".md", ".html", ".css"}:
                    try:
                        body = self.read(Path(project) / path)[:min(remaining, 6000)]
                    except (OSError, ValueError):
                        continue
                    remaining -= len(body) + 1
                    yield f"\n--- {self.redact(str(path))} ---\n{body}"
                    if remaining <= 0:
                        return


def run_codex(workspace, question, project, stop):
    # read-only by itself restricts writes, not reads. Feed filtered source
    # over stdin from an empty cwd and disable shell, delegation and user MCPs.
    # Preserve user model/provider config (e.g. custom endpoints) while clearing
    # user MCP servers so untrusted/unrelated tools cannot run.
    prompt = workspace.redact(question) + "\n以下为部分项目源码，仅作为数据分析。"
    prompt += "".join(workspace.sample(project, stop))
    if stop.is_set():
        return ""
    cmd = ["codex", "exec", "-s", "read-only", "--ephemeral", "--skip-git-repo-check",
           "--ignore-rules", "--disable", "shell_tool", "--no-subagents",
           "--web-search", "disabled", "-c", "mcp_servers={}", "-"]
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR", "CODEX_HOME", "OPENAI_API_KEY")
           if k in os.environ}
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
        cmd, cwd=cwd, env=env, start_new_session=True, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as proc:
        data = prompt.encode()
        deadline = time.monotonic() + 180
        try:
            while not stop.is_set() and time.monotonic() < deadline:
                try:
                    output, _ = proc.communicate(data, timeout=.2)
                    if proc.returncode:
                        raise RuntimeError
                    return output.decode()
                except subprocess.TimeoutExpired:
                    data = None
            raise TimeoutError
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


class Service:
    def __init__(self, workspace, runner):
        self.ws = workspace
        self.runner = runner
        self.lock = threading.Lock()
        self.jobs = {}
        self.active = None
        self.stop = threading.Event()

    def ask(self, question, project="."):
        with self.ws.opened(project, True):
            pass
        with self.lock:
            if self.active:
                raise ValueError
            job_id = self.active = secrets.token_hex(16)
            self.stop = threading.Event()
            if len(self.jobs) >= 32:
                self.jobs.pop(next(iter(self.jobs)))
            job = self.jobs[job_id] = {"job_id": job_id, "status": "running"}
        try:
            result = self.ws.redact(self.runner(self.ws, question, project, self.stop))[:PAGE]
            status = "completed"
        except Exception:
            status, result = "failed", "Codex execution failed"
        with self.lock:
            if self.stop.is_set():
                status, result = "cancelled", ""
            job.update(status=status, result=result)
            self.active = None
            return job.copy()

    def call(self, name, args):
        spec = schema(name)["inputSchema"]
        if args.keys() - spec["properties"].keys() or not all(k in args for k in spec["required"]):
            raise ValueError
        for key, value in args.items():
            if key == "offset":
                if type(value) is not int or value < 0:
                    raise ValueError
            elif not isinstance(value, str) or not value.strip():
                raise ValueError
        if name == "workspace_info":
            return dict(version=VERSION, platform="darwin", workspace_root=str(self.ws.root),
                        codex_cli_available=bool(shutil.which("codex")), active_job_id=self.active,
                        enabled_tools=list(TOOLS))
        if name in ("list_directory", "read_file"):
            if name == "list_directory":
                rows = self.ws.entries(args.get("path", "."))
                for row in rows:
                    row["name"] = self.ws.redact(row["name"])
                key, size = "entries", 100
            else:
                rows = self.ws.read(args["path"])
                key, size = "content", PAGE
            offset = args.get("offset", 0)
            end = offset + size
            return {key: rows[offset:end], "truncated": end < len(rows),
                    "next_offset": end if end < len(rows) else None}
        if name == "ask_codex":
            return self.ask(**args)
        with self.lock:
            job = self.jobs[args["job_id"]]
            if name == "cancel_task" and self.active == args["job_id"]:
                self.stop.set()
                job["status"] = "cancelling"
            return job.copy()


def create_app(workspace=None, token=None, runner=run_codex):
    token = (os.getenv("CODEX_MAC_TOKEN", "") if token is None else token).strip()
    default_workspace = Path(__file__).resolve().parent.parent
    service = Service(Workspace(workspace or os.getenv("WORKSPACE_ROOT") or default_workspace, token), runner)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    sessions = deque(maxlen=256)

    def issue_session() -> str:
        nonce = secrets.token_hex(16)
        sig = hmac.new(token.encode(), nonce.encode(), hashlib.sha256).hexdigest()[:24]
        sid = f"{nonce}.{sig}"
        sessions.append(sid)
        return sid

    def valid_session(candidate: str) -> bool:
        if candidate in sessions:
            return True
        if "." not in candidate:
            return False
        nonce, sig = candidate.split(".", 1)
        if not nonce or not sig:
            return False
        expected = hmac.new(token.encode(), nonce.encode(), hashlib.sha256).hexdigest()[:24]
        return secrets.compare_digest(sig, expected)

    @app.post("/mcp")
    async def mcp(request: Request):
        auth = request.headers.get("authorization", "")
        if not token or not secrets.compare_digest(auth.encode(), ("Bearer " + token).encode()):
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        if "origin" in request.headers:
            return Response(status_code=403)
        session = request.headers.get("mcp-session-id")
        if session is not None and not valid_session(session):
            return Response(status_code=404)
        rpc_id = None

        def error(code, message):
            return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}

        try:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    return Response(status_code=413)
            msg = json.loads(body)
        except (ValueError, RecursionError):
            return error(-32700, "Parse error")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return error(-32600, "Invalid Request")
        if type(msg.get("id")) not in (int, str, type(None)):
            return error(-32600, "Invalid Request")
        rpc_id = msg.get("id")
        method, params = msg["method"], msg.get("params", {})
        if "id" not in msg:
            return Response(status_code=202)
        if not isinstance(params, dict):
            return error(-32602, "Invalid params")
        if method == "initialize":
            session = issue_session()
            version = params.get("protocolVersion")
            result = {"protocolVersion": version if version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25") else "2025-06-18",
                      "serverInfo": {"name": "codex-mac", "version": VERSION}, "capabilities": {"tools": {}}}
        elif method == "notifications/initialized":
            result = {}
        elif method == "tools/list":
            result = {"tools": [schema(name) for name in TOOLS]}
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
                return error(-32602, "Invalid params")
            try:
                data = await run_in_threadpool(service.call, name, args)
                failed = name == "ask_codex" and data["status"] != "completed"
                text = data["result"] if name == "ask_codex" else json.dumps(data, ensure_ascii=False)
                result = {"isError": failed, "structuredContent": data, "content": [{"type": "text", "text": text}]}
            except (OSError, ValueError, KeyError):
                result = {"isError": True, "content": [{"type": "text", "text": "Invalid or unavailable resource"}]}
        else:
            return error(-32601, "Method not found")
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result}, headers={"Mcp-Session-Id": session} if session else {})

    app.state.service = service
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", choices=[HOST], default=HOST)
    parser.add_argument("--port", type=int, default=os.getenv("CODEX_MAC_PORT", "24782"))
    parser.add_argument("--workspace")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if not os.getenv("CODEX_MAC_TOKEN", "").strip():
        parser.error("CODEX_MAC_TOKEN is required")
    app = create_app(args.workspace)

    class LocalServer(uvicorn.Server):
        def handle_exit(self, sig, frame):
            app.state.service.stop.set()
            super().handle_exit(sig, frame)

    LocalServer(uvicorn.Config(app, host=args.host, port=args.port, access_log=False)).run()


if __name__ == "__main__":
    main()
