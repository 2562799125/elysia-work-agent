"""Small Coding/Review agent used by a worker slot.

The runner deliberately keeps the tool surface small. The model can request
safe file reads, safe file writes, and test commands whose working directory is
inside ``workspace_root``. A deployment can set ``AGENT_BACKEND=cli`` to use an
external CLI such as aider instead of the HTTP model loop.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import httpx

LogCallback = Callable[[str, str], Awaitable[None] | None]


class WorkspaceSecurityError(ValueError):
    """Raised when an agent attempts to leave its workspace root."""


class AgentRunner:
    def __init__(
        self,
        master_http_url: str | None = None,
        token: str | None = None,
        workspace_root: str | os.PathLike[str] | None = None,
        model: str | None = None,
        max_output_chars: int = 120_000,
    ) -> None:
        self.master_http_url = (master_http_url or os.getenv("MASTER_HTTP_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.token = token if token is not None else os.getenv("HUB_TOKEN", "")
        self.workspace_root = Path(workspace_root or os.getenv("WORKSPACE_ROOT", os.getcwd())).expanduser().resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.model = (model or os.getenv("AGENT_MODEL", "")).strip()
        self.max_output_chars = max(10_000, int(max_output_chars))
        self.backend = os.getenv("AGENT_BACKEND", os.getenv("AGENT_MODE", "api")).lower()
        self.cli = os.getenv("AGENT_CLI", "aider")
        self._cancelled: set[str] = set()

    def safe_path(
        self,
        relative_path: str | os.PathLike[str],
        *,
        base_dir: str | os.PathLike[str] | None = None,
        must_exist: bool = False,
    ) -> Path:
        """Confine the resolved path to the task directory inside the workspace."""
        raw = str(relative_path or "").strip()
        if not raw:
            raise WorkspaceSecurityError("path is empty")
        base = self.workspace_root if base_dir is None else (self.workspace_root / base_dir).resolve()
        if not base.is_relative_to(self.workspace_root):
            raise WorkspaceSecurityError("base directory escapes workspace root")
        candidate = (base / raw).resolve()
        if not candidate.is_relative_to(base):
            raise WorkspaceSecurityError(f"path escapes task directory: {raw}")
        if must_exist and not candidate.exists():
            raise FileNotFoundError(raw)
        return candidate

    def safe_cwd(self, subdir: str | os.PathLike[str] | None = None) -> Path:
        if not subdir:
            return self.workspace_root
        return self.safe_path(subdir, must_exist=True)

    def isolated_cwd(self, subdir: str | os.PathLike[str], isolation_id: str) -> Path:
        """Create a per-subtask worktree or directory under WORKSPACE_ROOT."""
        source = self.safe_cwd(subdir)
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", isolation_id)[:120] or "task"
        target = self.workspace_root / ".agent_worktrees" / safe_id
        # A symlink or a dot component must never turn the source into a worktree.
        if safe_id in {".", ".."} or target.resolve() != target:
            raise WorkspaceSecurityError("invalid isolation directory")
        if target.exists() and any(target.iterdir()):
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.mkdir(parents=True, exist_ok=True)
            completed = subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--force", str(target), "HEAD"],
                capture_output=True, text=True, timeout=30,
            )
            if completed.returncode == 0:
                return target
        except (OSError, subprocess.SubprocessError):
            pass
        # A non-Git workspace still gets an isolated copy. The original source
        # remains untouched while the Agent edits and tests this directory.
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(
            source, target, dirs_exist_ok=True, symlinks=True,
            ignore=shutil.ignore_patterns(".git", ".agent_worktrees", "__pycache__"),
        )
        return target

    @staticmethod
    def validate_command(command: str) -> str:
        command = str(command or "").strip()
        if not command:
            raise ValueError("command is empty")
        if "\x00" in command:
            raise ValueError("command contains NUL")
        # The subprocess is started with a safe cwd. Block the most common
        # shell escapes that explicitly change directory outside that cwd.
        if re.search(r"(?:^|[;&|]\s*)cd\s+(?:/|~|\.\.(?:/|$))", command):
            raise WorkspaceSecurityError("command attempts to leave workspace")
        if re.search(r"(?:^|[\s;&|])/(?:[^\s;&|]*)", command) or re.search(r"(?:^|[\s;&|])~(?:/|\s|$)", command):
            raise WorkspaceSecurityError("absolute paths are not allowed in commands")
        return command

    async def _emit(self, callback: LogCallback | None, stream: str, line: str) -> None:
        if callback is None:
            return
        result = callback(stream, line)
        if asyncio.iscoroutine(result):
            await result

    async def _run_process(
        self,
        command: str,
        cwd: Path,
        callback: LogCallback | None = None,
        task_id: str | None = None,
    ) -> int:
        command = self.validate_command(command)
        process_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name != "nt":
            process_kwargs["start_new_session"] = True
        proc = await asyncio.create_subprocess_shell(command, **process_kwargs)

        async def pump(reader: asyncio.StreamReader, stream: str) -> None:
            while True:
                line = await reader.readline()
                if not line:
                    break
                await self._emit(callback, stream, line.decode("utf-8", errors="replace").rstrip("\r\n"))

        pumps = [asyncio.create_task(pump(proc.stdout, "stdout")), asyncio.create_task(pump(proc.stderr, "stderr"))]
        try:
            while proc.returncode is None:
                if task_id and task_id in self._cancelled:
                    try:
                        if os.name != "nt":
                            os.killpg(proc.pid, 15)
                        else:
                            proc.terminate()
                    except (ProcessLookupError, PermissionError):
                        pass
                    break
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue
            await proc.wait()
        finally:
            await asyncio.gather(*pumps, return_exceptions=True)
        return int(proc.returncode or 0)

    async def resolve_model(self, requested: str | None = None, role: str | None = None) -> str:
        """Use an explicit model, configured AGENT_MODEL, or Master discovery."""
        explicit = (requested or "").strip() or self.model
        if explicit:
            return explicit
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.get(f"{self.master_http_url}/v1/models", headers=headers,
                                            params={"role": role} if role else {})
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"无法从 Master /v1/models 获取模型 ({type(exc).__name__})") from exc
        # Master orders eligible providers and defaults. Avoid caching across
        # tasks because a general slot can serve a different role each time.
        rows = payload.get("data") if isinstance(payload, dict) else None
        excluded = ("embed", "rerank", "audio", "tts", "whisper", "moderation",
                    "image", "dall-e", "transcri", "realtime", "speech", "video")
        for row in rows if isinstance(rows, list) else []:
            mid = row.get("id") if isinstance(row, dict) else None
            if isinstance(mid, str) and mid.strip() and not any(word in mid.lower() for word in excluded):
                return mid.strip()
        raise RuntimeError(f"{role or 'Agent'} 暂无可用对话模型，请检查供应商、角色或 AGENT_MODEL")

    async def _chat(self, messages: list[dict[str, str]], model: str | None = None, role: str | None = None) -> str:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if not ((model or "").strip() or self.model):
            headers["X-Agent-Auto-Model"] = "1"
        payload = {"model": await self.resolve_model(model, role), "messages": messages, "temperature": 0, "stream": False}
        if role:
            payload["role"] = str(role).lower()
        async with httpx.AsyncClient(timeout=httpx.Timeout(400.0, connect=15.0)) as client:
            response = await client.post(f"{self.master_http_url}/v1/chat/completions", json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        return str(message.get("content", ""))

    @staticmethod
    def _extract_json(text: str) -> Any:
        text = (text or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
            text = re.sub(r"\s*```$", "", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"(\{.*\}|\[.*\])", text, flags=re.S)
            if match:
                try:
                    return json.loads(match.group(1))
                except json.JSONDecodeError:
                    pass
        return None

    async def run_agent(
        self,
        task_id: str,
        prompt: str,
        *,
        role: str = "coder",
        subdir: str = "",
        test_command: str = "",
        max_rounds: int = 3,
        isolation_id: str | None = None,
        model: str | None = None,
        callback: LogCallback | None = None,
    ) -> dict[str, Any]:
        """Run a bounded coding/review loop and return a small result object."""
        if self.backend == "cli":
            cli_cwd = self.isolated_cwd(subdir, isolation_id) if isolation_id else self.safe_cwd(subdir)
            return await self._run_cli(task_id, prompt, role, cli_cwd, test_command, callback)
        cwd = self.isolated_cwd(subdir, isolation_id) if isolation_id else self.safe_cwd(subdir)
        self._cancelled.discard(task_id)
        system = (
            "You are a disciplined software engineering agent. Work only inside the supplied workspace. "
            "Respond with JSON only. Allowed actions are read, write, run, and done. "
            "Each action is an object such as {action:'read',path:'src/a.py'}, "
            "{action:'write',path:'src/a.py',content:'...'}, "
            "{action:'run',command:'pytest -q'}, or {action:'done',status:'PASS',message:'...'}."
        )
        context = (
            f"Role: {role}\nWorkspace: {cwd}\nTask: {prompt}\n"
            f"Test command: {test_command or '(none)'}\n"
            "Return one JSON action or a JSON array of actions."
        )
        role_hint = role.lower()
        if role_hint == "planner":
            context += " For planning, return an object with a subtasks array. Each subtask needs title, files, and acceptance."
        elif role_hint == "reviewer":
            context += " For review, return an object with decision PASS or REJECT and a feedback string."
        elif role_hint == "coder":
            context += " After editing and testing, return a done action or an object containing diff and test_output."
        history: list[dict[str, str]] = [{"role": "system", "content": system}, {"role": "user", "content": context}]
        result: dict[str, Any] = {"status": "completed", "rounds": 0, "message": ""}
        for round_no in range(1, max(1, int(max_rounds)) + 1):
            if task_id in self._cancelled:
                result.update(status="killed", rounds=round_no - 1)
                break
            result["rounds"] = round_no
            answer = await self._chat(history, model=model, role=role)
            await self._emit(callback, "agent", answer)
            parsed = self._extract_json(answer)
            actions = parsed if isinstance(parsed, list) else [parsed] if isinstance(parsed, dict) else []
            if not actions:
                result.update(status="completed", message=answer)
                break
            # Planner and reviewer prompts intentionally return a structured
            # decision rather than a tool action. Preserve that object so the
            # master orchestrator can consume subtasks, PASS, or REJECT.
            if isinstance(parsed, dict) and role.lower() in {"planner", "reviewer"}:
                if role.lower() == "planner" and isinstance(parsed.get("subtasks"), list):
                    result.update(parsed)
                    result["status"] = "completed"
                    break
                if role.lower() == "reviewer" and any(key in parsed for key in ("decision", "result", "verdict")):
                    result.update(parsed)
                    result["status"] = str(parsed.get("decision") or parsed.get("result") or parsed.get("verdict"))
                    break
            if isinstance(parsed, dict) and role.lower() == "coder" and any(key in parsed for key in ("diff", "git_diff", "test_output", "tests")):
                result.update(parsed)
                result["status"] = str(parsed.get("status", "completed"))
                break
            observations: list[str] = []
            finished = False
            for action in actions:
                if not isinstance(action, dict):
                    continue
                kind = str(action.get("action", "")).lower()
                try:
                    if kind == "read":
                        path = self.safe_path(str(action.get("path", "")), base_dir=cwd, must_exist=True)
                        data = path.read_text(encoding="utf-8", errors="replace")[: self.max_output_chars]
                        observations.append(f"READ {path.relative_to(cwd)}\n{data}")
                    elif kind == "write":
                        path = self.safe_path(str(action.get("path", "")), base_dir=cwd)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(str(action.get("content", "")), encoding="utf-8")
                        observations.append(f"WROTE {path.relative_to(cwd)}")
                    elif kind == "run":
                        code = await self._run_process(str(action.get("command", "")), cwd, callback, task_id)
                        observations.append(f"RUN exit_code={code}")
                    elif kind == "done":
                        result.update(action)
                        result.update(status=str(action.get("status", "completed")), message=str(action.get("message", "")))
                        finished = True
                    else:
                        observations.append(f"UNKNOWN_ACTION {kind}")
                except Exception as exc:
                    observations.append(f"ERROR {kind}: {exc}")
            if finished:
                break
            history.append({"role": "assistant", "content": answer})
            history.append({"role": "user", "content": "\n\n".join(observations) + "\nContinue with the next JSON action or done."})
        if test_command and role.lower() in {"coder", "general"} and task_id not in self._cancelled:
            try:
                await self._emit(callback, "agent", f"Running final test command: {test_command}")
                test_code = await self._run_process(test_command, cwd, callback, task_id)
                result["test_exit_code"] = test_code
                if test_code != 0 and result.get("status") not in {"REJECT", "failed", "killed"}:
                    result["status"] = "failed"
            except Exception as exc:
                result["test_exit_code"] = -1
                result["status"] = "failed"
                result["message"] = f"final test failed to start: {exc}"
        result.setdefault("workdir", str(cwd))
        if role.lower() in {"coder", "general"} and task_id not in self._cancelled:
            try:
                diff = subprocess.run(["git", "-C", str(cwd), "diff", "--no-ext-diff"], capture_output=True, text=True, timeout=30)
                if diff.returncode == 0:
                    result.setdefault("diff", diff.stdout)
            except (OSError, subprocess.SubprocessError):
                pass
        return result

    def cancel(self, task_id: str) -> None:
        self._cancelled.add(task_id)

    async def _run_cli(
        self,
        task_id: str,
        prompt: str,
        role: str,
        cwd: Path,
        test_command: str,
        callback: LogCallback | None,
    ) -> dict[str, Any]:
        command = f"{shlex.quote(self.cli)} {shlex.quote(prompt)}"
        code = await self._run_process(command, cwd, callback, task_id)
        return {"status": "completed" if code == 0 else "failed", "exit_code": code, "role": role}
