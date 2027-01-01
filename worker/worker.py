"""Generic Agent worker slot client.

A worker can run on the same computer as the master or on another machine
reachable through Tailscale. It reconnects automatically, reports registration
metadata, streams subprocess output line by line, and accepts run/kill commands.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import websockets
except ImportError:  # pragma: no cover
    websockets = None  # type: ignore

try:
    from .agent_runner import (
        AgentRunner, WorkspaceSecurityError, probe_backends, canonical_backend,
        installed_agent_plugins, reload_agent_plugins, sanitized_child_env,
    )
except ImportError:
    from agent_runner import (
        AgentRunner, WorkspaceSecurityError, probe_backends, canonical_backend,
        installed_agent_plugins, reload_agent_plugins, sanitized_child_env,
    )


# Older Workers ignore new files during the first in-place sync.
try:
    if __package__:
        from . import pty_manager
    else:
        import pty_manager
except ModuleNotFoundError:
    pty_manager = None


class WorkerClient:
    def __init__(
        self,
        master_url: str | None = None,
        token: str | None = None,
        slot_id: str | None = None,
        role: str | None = None,
        workspace: str | os.PathLike[str] | None = None,
        host_name: str | None = None,
        reconnect_seconds: float = 3.0,
        device_id: str | None = None,
    ) -> None:
        self.master_url = master_url or os.getenv("MASTER_WS_URL", "ws://127.0.0.1:8000/ws/worker")
        self.token = token if token is not None else os.getenv("DEVICE_TOKEN") or os.getenv("HUB_TOKEN", "")
        self.slot_id = slot_id or os.getenv("SLOT_ID", f"{socket.gethostname()}-general-1")
        self.device_id = device_id or os.getenv("DEVICE_ID") or self.slot_id
        self.role = role or os.getenv("WORKER_ROLE", "general")
        self.workspace = Path(workspace or os.getenv("WORKSPACE_ROOT", os.getcwd())).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.host_name = host_name or os.getenv("HOST_NAME", socket.gethostname())
        self.reconnect_seconds = max(0.5, float(reconnect_seconds))
        # AgentRunner calls the Master HTTP proxy. Derive its URL from the
        # worker WebSocket when a separate MASTER_HTTP_URL is not provided so
        # remote Tailscale workers use the same host automatically.
        runner_http = os.getenv("MASTER_HTTP_URL")
        if not runner_http:
            runner_http = self.master_url.replace("wss://", "https://").replace("ws://", "http://")
            if runner_http.endswith("/ws/worker"):
                runner_http = runner_http[:-len("/ws/worker")]
        self.agent_runner = AgentRunner(master_http_url=runner_http, token=self.token, workspace_root=self.workspace)
        self.agent_backend = canonical_backend(os.getenv("AGENT_BACKEND", os.getenv("AGENT_MODE", self.agent_runner.backend)), os.getenv("AGENT_CLI", self.agent_runner.cli))
        self.agent_cli = os.getenv("AGENT_CLI", self.agent_runner.cli)
        self.ws: Any = None
        self.running: dict[str, asyncio.Task[Any]] = {}
        self.processes: dict[str, asyncio.subprocess.Process] = {}
        self._killed: set[str] = set()
        self._stopping = False
        self._send_lock = asyncio.Lock()
        self.pty = (pty_manager.LivePtyManager(self._pty_output, self.workspace, self._pty_state)
                    if pty_manager else None)

    def registration(self) -> dict[str, Any]:
        # Re-scan before every fresh Master session. A package installed while
        # this Worker was offline is therefore picked up without touching any
        # other Worker or replacing core source files.
        reload_agent_plugins()
        self.agent_backend = canonical_backend(
            os.getenv("AGENT_BACKEND", os.getenv("AGENT_MODE", self.agent_runner.backend)),
            os.getenv("AGENT_CLI", self.agent_runner.cli),
        )
        plugins = installed_agent_plugins()
        return {
            "type": "register",
            "device_id": self.device_id,
            "worker_version": "1.1.0",
            "capabilities": ["command", "agent", "kill_task", "sync_worker", "restart_worker", "git_diff", "list_dirs"]
                            + (["pty"] if self.pty else []),
            "pty_shell": bool(self.pty and os.getenv("AGENT_PTY_ALLOW_SHELL") == "1"),
            "plugin_versions": {item["id"]: item.get("version", "") for item in plugins},
            "slot_id": self.slot_id,
            "host_name": self.host_name,
            # hostname is retained for older masters.
            "hostname": self.host_name,
            "role": self.role,
            "workspace": str(self.workspace),
            "status": "idle",
            "os": platform.platform(),
            "agent_backend": self.agent_backend,
            "agent_mode": "cli" if self.agent_backend.startswith("cli:") else self.agent_backend,
            "agent_cli": self.agent_backend.split(":", 1)[1] if self.agent_backend.startswith("cli:") else "",
            "agent_backends": probe_backends(),
            "agent_plugins": plugins,
        }

    async def send(self, message: dict[str, Any]) -> None:
        if self.ws is None:
            return
        async with self._send_lock:
            await self.ws.send(json.dumps(message, ensure_ascii=False))

    async def send_log(self, task_id: str, stream: str, line: str, **extra: Any) -> None:
        message = {"type": "log", "slot_id": self.slot_id, "task_id": task_id, "stream": stream, "line": line}
        message.update(extra)
        try:
            await self.send(message)
        except Exception:
            pass

    async def _pump(self, reader: asyncio.StreamReader, task_id: str, stream: str, collector: list[str] | None = None) -> None:
        while True:
            line = await reader.readline()
            if not line:
                return
            try:
                text = line.decode("utf-8")
            except UnicodeDecodeError:
                text = line.decode("gbk", errors="replace")
            cleaned = text.rstrip("\r\n")
            if collector is not None:
                collector.append(cleaned if stream == "stdout" else f"[{stream}] {cleaned}")
                if len(collector) > 200:
                    del collector[:len(collector) - 200]
            await self.send_log(task_id, stream, cleaned)

    def safe_cwd(self, subdir: str | None) -> Path:
        raw = str(subdir or "").strip()
        cwd = self.workspace if not raw else (self.workspace / raw).resolve()
        try:
            cwd.relative_to(self.workspace)
        except ValueError as exc:
            raise WorkspaceSecurityError(f"subdir escapes WORKSPACE_ROOT: {raw}") from exc
        if not cwd.is_dir():
            raise WorkspaceSecurityError(f"subdir is not a directory: {raw}")
        return cwd

    async def _run_shell_task(self, task_id: str, command: str, subdir: str) -> tuple[int, str]:
        cwd = self.safe_cwd(subdir)
        command = AgentRunner.validate_command(command)
        process_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": sanitized_child_env(),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name != "nt":
            process_kwargs["start_new_session"] = True
        proc = await asyncio.create_subprocess_shell(command, **process_kwargs)
        self.processes[task_id] = proc
        output_lines: list[str] = []
        pumps = [asyncio.create_task(self._pump(proc.stdout, task_id, "stdout", output_lines)),
                 asyncio.create_task(self._pump(proc.stderr, task_id, "stderr", output_lines))]
        status = "succeeded"
        try:
            code = await proc.wait()
            if task_id in self._killed:
                status = "killed"
            elif code != 0:
                status = "failed"
        except asyncio.CancelledError:
            status = "killed"
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except (ProcessLookupError, PermissionError):
                pass
            raise
        finally:
            await asyncio.gather(*pumps, return_exceptions=True)
            self.processes.pop(task_id, None)
        if not hasattr(self, "_task_outputs"):
            self._task_outputs: dict[str, str] = {}
        self._task_outputs[task_id] = "\n".join(output_lines)[-12000:]
        return int(proc.returncode or 0), status

    async def _run_agent_task(self, task_id: str, message: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        payload = message.get("payload")
        prompt = str(message.get("prompt") or message.get("command") or (json.dumps(payload, ensure_ascii=False) if payload is not None else ""))
        role = str(message.get("role") or message.get("agent_kind") or (payload or {}).get("kind") or self.role)
        subdir = str(message.get("subdir") or "")
        test_command = str(message.get("test_command") or (payload or {}).get("test_command") or "")
        max_rounds = int(message.get("max_rounds") or (payload or {}).get("max_rounds") or 3)
        model = str(message.get("model") or (payload or {}).get("model") or "").strip() or None
        agent_backend = str(message.get("agent_backend") or (payload or {}).get("agent_backend") or "").strip() or None
        agent_mode = str(message.get("agent_mode") or (payload or {}).get("agent_mode") or "").strip() or None
        agent_cli = str(message.get("agent_cli") or (payload or {}).get("agent_cli") or "").strip() or None
        backend = agent_backend or agent_mode or self.agent_backend
        if backend == "cli" and agent_cli:
            backend = f"cli:{agent_cli}"
        backend = canonical_backend(backend, agent_cli)
        row = next((item for item in probe_backends() if item["id"] == backend), None)
        if not row or not row["available"]:
            return 127, "failed", {"status": "failed", "output": row["status_reason"] if row else "未知后端"}
        # The adapter owns the executable. A plugin id need not match its binary.
        agent_cli = None
        isolation_id = None
        if role.lower() == "coder" and isinstance(payload, dict):
            isolation_id = f"{payload.get('pipeline_id', 'pipeline')}-{(payload.get('subtask') or {}).get('subtask_id', task_id)}"

        async def callback(stream: str, line: str) -> None:
            await self.send_log(task_id, stream, line, phase="agent", role=role)

        result = await self.agent_runner.run_agent(task_id, prompt, role=role, subdir=subdir,
                                                   test_command=test_command, max_rounds=max_rounds,
                                                   isolation_id=isolation_id,
                                                   model=model,
                                                   backend=backend,
                                                   cli=agent_cli,
                                                   callback=callback)
        status = str(result.get("status", "completed")).lower()
        exit_code = int(result.get("exit_code", 0) or 0)
        return exit_code, "succeeded" if status in {"pass", "passed", "succeeded", "completed"} else status, result

    async def execute(self, message: dict[str, Any]) -> None:
        task_id = str(message.get("task_id") or "")
        if not task_id:
            await self.send({"type": "error", "error": "task_id is required"})
            return
        command = str(message.get("command") or "").strip()
        mode = str(message.get("mode") or message.get("agent_mode") or "shell").lower()
        self._killed.discard(task_id)
        try:
            await self.send({"type": "task_started", "slot_id": self.slot_id, "task_id": task_id,
                             "status": "running", "phase": "executing", "role": self.role})
            result: Any = None
            output_text = ""
            if mode in {"agent", "coding", "review", "planner"} or message.get("prompt") or message.get("payload"):
                exit_code, status, result = await self._run_agent_task(task_id, message)
            else:
                exit_code, status = await self._run_shell_task(task_id, command, str(message.get("subdir") or ""))
                output_text = getattr(self, "_task_outputs", {}).pop(task_id, "")
            await self.send({"type": "task_done", "slot_id": self.slot_id, "task_id": task_id,
                             "exit_code": exit_code, "status": status, "result": result, "output": output_text})
        except asyncio.CancelledError:
            await self.send({"type": "task_done", "slot_id": self.slot_id, "task_id": task_id,
                             "exit_code": -15, "status": "killed"})
        except Exception as exc:
            await self.send_log(task_id, "stderr", str(exc), phase="worker")
            await self.send({"type": "task_done", "slot_id": self.slot_id, "task_id": task_id,
                             "exit_code": -1, "status": "failed", "error": str(exc)})
        finally:
            self.running.pop(task_id, None)

    async def kill(self, task_id: str) -> None:
        self._killed.add(task_id)
        proc = self.processes.get(task_id)
        had_process = proc is not None
        if proc and proc.returncode is None:
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    if os.name != "nt":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except (ProcessLookupError, PermissionError):
                    proc.kill()
        task = self.running.get(task_id)
        if task and not task.done() and not had_process:
            # The process waiter generally emits task_done itself. Cancellation
            # is a fallback for agent tasks that are in an HTTP model call.
            task.cancel()

    async def _apply_sync_worker(self, message: dict[str, Any]) -> None:
        files = message.get("files")
        if not isinstance(files, dict) or not files:
            await self.send({"type": "error", "error": "sync_worker files are required"})
            return
        allowed = {"worker.py", "agent_runner.py", "plugin_loader.py", "pty_manager.py"}
        worker_dir = Path(__file__).resolve().parent
        updated: list[str] = []
        for name, content in files.items():
            if name not in allowed or not isinstance(content, str):
                continue
            target = worker_dir / name
            tmp = worker_dir / f".{name}.tmp"
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, target)
            updated.append(name)
        await self.send_log("sync", "stdout", f"Worker synced files: {', '.join(updated) or 'none'}")
        if updated and message.get("restart", True):
            if self.pty:
                await self.pty.close_all()
            self.restart()

    def restart(self) -> None:
        worker_dir = Path(__file__).resolve().parent
        script_path = str(Path(__file__).resolve())
        args = [sys.executable, script_path, *sys.argv[1:]]
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen(args, cwd=str(worker_dir), creationflags=flags, close_fds=True)
        else:
            # Keep the PID monitored by start_local.py.
            os.execv(sys.executable, args)
        asyncio.create_task(self.stop())

    async def _pty_output(self, sid, chunk, clean):
        await self.send(dict(type="pty_output", slot_id=self.slot_id, session_id=sid,
                             data=chunk, text=clean, ts=time.time()))

    async def _pty_state(self, info):
        await self.send(dict(type="pty_state", slot_id=self.slot_id, **info))

    def _pty_directory(self, subdir, sid, isolate):
        source = self.safe_cwd(subdir)
        if not isolate:
            return source, ""
        # Avoid automatic git init/add in arbitrary user directories.
        def git(path, *args):
            result = subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                                    text=True, timeout=10)
            if result.returncode:
                raise ValueError("独立分支需要已有提交的 Git 仓库")
            return result.stdout.strip()

        repo = Path(git(source, "rev-parse", "--show-toplevel")).resolve()
        repo.relative_to(self.workspace)
        git(repo, "rev-parse", "--verify", "HEAD")
        name = "pty-" + sid
        target = self.agent_runner.isolated_cwd(str(repo.relative_to(self.workspace)), name, require_branch=True)
        branch = git(target, "branch", "--show-current")
        if branch != "agent/" + name:
            raise ValueError("未创建独立 Git 分支")
        cwd = self.safe_cwd(str(target / source.relative_to(repo)))
        cwd.relative_to(target)
        return cwd, branch

    def _rpc_cwd(self, raw: Any) -> Path:
        """Resolve an RPC cwd and keep it strictly inside this worker root."""
        value = str(raw or "").strip()
        candidate = (Path(value).expanduser() if os.path.isabs(value) else self.workspace / value).resolve()
        try:
            candidate.relative_to(self.workspace.resolve())
        except ValueError as exc:
            raise WorkspaceSecurityError("cwd escapes WORKSPACE_ROOT") from exc
        if not candidate.is_dir():
            raise WorkspaceSecurityError("cwd is not a directory")
        return candidate

    @staticmethod
    def _git_argv(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                              timeout=10, shell=False)

    def _git_diff_rpc(self, cwd: Path) -> dict[str, Any]:
        probe = self._git_argv(cwd, "rev-parse", "--show-toplevel")
        if probe.returncode:
            return {"is_git": False, "branch": "", "cwd": str(cwd), "files": [], "diff": "", "truncated": False}
        branch = self._git_argv(cwd, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        status = self._git_argv(cwd, "status", "--porcelain").stdout
        numstat = self._git_argv(cwd, "diff", "--numstat", "HEAD")
        diff_result = self._git_argv(cwd, "diff", "HEAD")
        if numstat.returncode:
            numstat = self._git_argv(cwd, "diff", "--numstat")
        if diff_result.returncode:
            diff_result = self._git_argv(cwd, "diff")
        stat_rows: dict[str, tuple[int, int]] = {}
        for line in numstat.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                try:
                    additions = int(parts[0]) if parts[0].isdigit() else 0
                    deletions = int(parts[1]) if parts[1].isdigit() else 0
                except ValueError:
                    additions = deletions = 0
                stat_rows[parts[-1]] = (additions, deletions)
        files = []
        for line in status.splitlines():
            if len(line) < 3:
                continue
            code, path = line[:2], line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[-1]
            additions, deletions = stat_rows.get(path, (0, 0))
            status_code = code.strip() or "?"
            if status_code == "??":
                status_code = "?"
            elif status_code not in {"M", "A", "D", "R", "C", "U"}:
                status_code = status_code[-1:] or "?"
            files.append({"path": path, "status": status_code,
                          "additions": additions, "deletions": deletions})
        # Include changed paths which are not represented in porcelain output.
        known = {item["path"] for item in files}
        for path, (additions, deletions) in stat_rows.items():
            if path not in known:
                files.append({"path": path, "status": "M", "additions": additions, "deletions": deletions})
        raw_diff = diff_result.stdout or ""
        truncated = len(raw_diff) > 65536
        return {"is_git": True, "branch": branch, "cwd": str(cwd), "files": files,
                "diff": raw_diff[:65536], "truncated": truncated}

    def _worktree_root_and_repo(self, cwd: Path) -> tuple[Path, Path]:
        top = self._git_argv(cwd, "rev-parse", "--show-toplevel")
        common = self._git_argv(cwd, "rev-parse", "--git-common-dir")
        if top.returncode or common.returncode:
            raise ValueError("当前目录不是 Git 仓库")
        worktree = Path(top.stdout.strip()).resolve()
        common_path = Path(common.stdout.strip())
        if not common_path.is_absolute():
            common_path = (cwd / common_path).resolve()
        common_path = common_path.resolve()
        repo = common_path.parent if common_path.name == ".git" else worktree
        repo = repo.resolve()
        repo.relative_to(self.workspace.resolve())
        return worktree, repo

    def _worktree_merge_rpc(self, cwd: Path, branch: str) -> dict[str, Any]:
        worktree, repo = self._worktree_root_and_repo(cwd)
        branch = str(branch or "").strip()
        if not branch or branch in {"main", "master"}:
            raise ValueError("只允许合并非 main/master 分支")
        current = self._git_argv(worktree, "branch", "--show-current").stdout.strip()
        if current and current != branch:
            raise ValueError("branch 与当前 worktree 不匹配")
        clean = self._git_argv(repo, "status", "--porcelain")
        if clean.returncode:
            raise ValueError(clean.stderr.strip() or "无法检查主仓库状态")
        if clean.stdout.strip():
            raise ValueError("主仓库存在未提交改动")
        result = self._git_argv(repo, "merge", "--no-commit", "--no-ff", branch)
        if result.returncode:
            conflicts = self._git_argv(repo, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            self._git_argv(repo, "merge", "--abort")
            return {"ok": False, "status": 409, "error": "合并冲突", "conflict_files": conflicts,
                    "branch": branch, "cwd": str(cwd)}
        return {"ok": True, "status": 200, "branch": branch, "cwd": str(cwd), "merged": True}

    def _worktree_cleanup_rpc(self, cwd: Path, branch: str, force: bool = False) -> dict[str, Any]:
        worktree, repo = self._worktree_root_and_repo(cwd)
        if worktree == repo:
            raise ValueError("不能清理主工作树")
        branch = str(branch or "").strip()
        if branch:
            current = self._git_argv(worktree, "branch", "--show-current").stdout.strip()
            if current and current != branch:
                raise ValueError("branch 与当前 worktree 不匹配")
        isolation_id = worktree.name
        result = self.agent_runner.remove_worktree(str(repo), isolation_id, force=bool(force))
        return {"ok": True, "status": 200, "cwd": str(cwd), **result}

    async def _handle_rpc(self, message: dict[str, Any]) -> None:
        rid = str(message.get("request_id") or "")
        reply: dict[str, Any] = {"type": "rpc_reply", "request_id": rid, "ok": False}
        try:
            cwd = self._rpc_cwd(message.get("cwd"))
            kind = message.get("type")
            if kind == "git_diff_req":
                reply.update(ok=True, **await asyncio.to_thread(self._git_diff_rpc, cwd))
            elif kind == "list_dirs_req":
                target = self._rpc_cwd(message.get("subdir") or "")
                workspace = self.workspace.resolve()
                dirs = []
                for entry in target.iterdir():
                    if not entry.is_dir() or entry.name.startswith(".") or entry.name in {"node_modules", "__pycache__", ".venv", ".agent_worktrees"}:
                        continue
                    try:
                        entry.resolve().relative_to(workspace)
                    except ValueError:
                        continue
                    dirs.append({"name": entry.name, "path": entry.resolve().relative_to(workspace).as_posix(), "is_git": (entry / ".git").exists()})
                dirs.sort(key=lambda item: item["name"].casefold())
                reply.update(ok=True, root=str(self.workspace), cwd=str(target), dirs=dirs[:100])
            elif kind == "worktree_merge_req":
                reply.update(await asyncio.to_thread(self._worktree_merge_rpc, cwd, message.get("branch", "")))
            elif kind == "worktree_cleanup_req":
                reply.update(await asyncio.to_thread(self._worktree_cleanup_rpc, cwd, message.get("branch", ""), bool(message.get("force", False))))
            else:
                reply["error"] = "unknown RPC"
        except Exception as exc:
            reply["error"] = str(exc)[:500]
        await self.send(reply)

    async def _handle_pty(self, message):
        kind = message["type"]
        sid = message.get("session_id") or self.pty.default
        backend = message.get("backend", "")
        try:
            if kind == "pty_start":
                max_pty = max(1, min(8, int(os.getenv("AGENT_MAX_PTY_PER_SLOT", "4"))))
                if (not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid or "")
                        or sid in self.pty.sessions or len(self.pty.sessions) >= max_pty):
                    raise ValueError("invalid or active session")
                argv = pty_manager.commands().get(backend)
                if not argv:
                    raise ValueError("PTY backend unavailable")
                cwd, branch = await asyncio.to_thread(
                    self._pty_directory, message.get("subdir"), sid, message.get("use_worktree", True))
                await self.pty.start(sid, argv, cwd, os.environ, message.get("cols", 120),
                                     message.get("rows", 32), branch=branch)
            elif kind == "pty_input":
                await asyncio.wait_for(self.pty.write(sid, message["data"]), 5)
            elif kind == "pty_resize":
                await self.pty.resize(sid, message["cols"], message["rows"])
            elif kind == "pty_stop":
                await self.pty.stop(sid)
        except Exception as exc:
            info = self.pty.status(sid)
            if info["status"] != "running":
                info = dict(session_id=sid, backend=backend, cwd="", status="failed", exit_code=None)
            await self._pty_state(dict(info, error=str(exc)[:300]))

    async def handle(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind in ("git_diff_req", "worktree_merge_req", "worktree_cleanup_req", "list_dirs_req"):
            await self._handle_rpc(message)
            return
        if self.pty and kind in ("pty_start", "pty_input", "pty_resize", "pty_stop"):
            await self._handle_pty(message)
        elif kind == "run_task":
            task_id = str(message.get("task_id") or "")
            if task_id in self.running:
                await self.send({"type": "error", "error": "task already running", "task_id": task_id})
                return
            task = asyncio.create_task(self.execute(message))
            self.running[task_id] = task
        elif kind == "kill_task":
            await self.kill(str(message.get("task_id") or ""))
        elif kind == "sync_worker":
            await self._apply_sync_worker(message)
        elif kind == "restart_worker" and not self.running:
            if self.pty:
                await self.pty.close_all()
            self.restart()
        elif kind == "ping":
            await self.send({"type": "pong", "slot_id": self.slot_id})

    async def heartbeat(self) -> None:
        while self.ws is not None and not self._stopping:
            await asyncio.sleep(10)
            try:
                await self.send({"type": "heartbeat", "slot_id": self.slot_id, "status": "busy" if self.running else "idle"})
            except Exception:
                return

    async def session(self) -> None:
        if websockets is None:
            raise RuntimeError("install websockets before starting worker")
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        # websockets renamed extra_headers to additional_headers. Support both
        # so the worker stays usable across the common package versions.
        try:
            connector = websockets.connect(self.master_url, additional_headers=headers, ping_interval=20, ping_timeout=20, proxy=None)
        except TypeError:  # pragma: no cover
            connector = websockets.connect(self.master_url, extra_headers=headers, ping_interval=20, ping_timeout=20)
        async with connector as ws:
            self.ws = ws
            await self.send(self.registration())
            heartbeat = asyncio.create_task(self.heartbeat())
            try:
                async for raw in ws:
                    try:
                        message = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(message, dict):
                        await self.handle(message)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
                self.ws = None
                if self.pty:
                    await self.pty.close_all()
                # A disconnected slot cannot safely report process output.
                # Stop local work so a reconnect does not inherit orphaned
                # tasks that the master believes are offline.
                for task_id in list(self.running):
                    await self.kill(task_id)

    @staticmethod
    def _set_windows_keep_awake(enable: bool) -> None:
        """Allow display sleep while keeping Windows system/network awake for tasks."""
        if os.name != "nt":
            return
        try:
            import ctypes
            es_continuous = 0x80000000
            es_system_required = 0x00000001
            flags = (es_continuous | es_system_required) if enable else es_continuous
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    async def run_forever(self) -> None:
        self._stopping = False
        self._set_windows_keep_awake(True)
        try:
            while not self._stopping:
                try:
                    await self.session()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self.ws is not None:
                        self.ws = None
                    print(f"[worker {self.slot_id}] connection lost: {exc}", flush=True)
                if not self._stopping:
                    await asyncio.sleep(self.reconnect_seconds)
        finally:
            self._set_windows_keep_awake(False)

    async def stop(self) -> None:
        self._stopping = True
        if self.pty:
            await self.pty.close_all()
        for task_id in list(self.running):
            await self.kill(task_id)
        if self.ws is not None:
            await self.ws.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Agent Hub worker slot")
    parser.add_argument("--master", default=os.getenv("MASTER_WS_URL", "ws://127.0.0.1:8000/ws/worker"))
    parser.add_argument("--token", default=os.getenv("DEVICE_TOKEN") or os.getenv("HUB_TOKEN", ""))
    parser.add_argument("--device-id", default=os.getenv("DEVICE_ID"))
    parser.add_argument("--slot-id", default=os.getenv("SLOT_ID"))
    parser.add_argument("--role", default=os.getenv("WORKER_ROLE", "general"))
    parser.add_argument("--workspace", default=os.getenv("WORKSPACE_ROOT", os.getcwd()))
    parser.add_argument("--host-name", default=os.getenv("HOST_NAME", socket.gethostname()))
    return parser.parse_args()


async def _main() -> None:
    args = parse_args()
    worker = WorkerClient(args.master, args.token, args.slot_id, args.role, args.workspace, args.host_name, device_id=args.device_id)
    try:
        await worker.run_forever()
    except KeyboardInterrupt:
        await worker.stop()


if __name__ == "__main__":
    asyncio.run(_main())
