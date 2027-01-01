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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence

import httpx

LogCallback = Callable[[str, str], Awaitable[None] | None]

_SENSITIVE_CONTROL_ENV_KEYS = frozenset({
    "HUB_TOKEN",
    "DEVICE_TOKEN",
    "WORKER_TOKEN",
    "CODEX_MAC_TOKEN",
    "API_KEYS",
    "DEEPSEEK_KEYS",
})


def sanitized_child_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment without workbench control credentials."""
    env = dict(os.environ if base_env is None else base_env)
    for key in list(env):
        if key in _SENSITIVE_CONTROL_ENV_KEYS:
            env.pop(key, None)
    return env


@dataclass(frozen=True)
class AgentAdapter:
    """One executable Agent platform registered by a stable backend id."""

    backend_id: str
    label: str
    executable: str = ""
    args_builder: Callable[[str, str], Sequence[str]] | None = None

    def build_args(self, prompt: str, test_command: str = "") -> list[str]:
        if self.args_builder is None:
            return [self.executable, prompt]
        return list(self.args_builder(prompt, test_command))


AGENT_ADAPTERS: dict[str, AgentAdapter] = {}


def register_agent_adapter(adapter: AgentAdapter) -> AgentAdapter:
    """Register or replace an Agent adapter for this worker process."""
    key = adapter.backend_id.strip().lower()
    if not key or key == "api" or not key.startswith("cli:"):
        raise ValueError("adapter ids must be cli:<name>")
    AGENT_ADAPTERS[key] = adapter
    return adapter


def _cli_args(executable: str, *fixed: str) -> Callable[[str, str], Sequence[str]]:
    return lambda prompt, test_command: [executable, *fixed, prompt]


register_agent_adapter(AgentAdapter("cli:codebuddy", "WorkBuddy / CodeBuddy", "codebuddy",
                                    lambda prompt, test: ["codebuddy", "-p", prompt, "--permission-mode", "acceptEdits"]))
register_agent_adapter(AgentAdapter("cli:codex", "Codex CLI", "codex",
                                    lambda prompt, test: ["codex", "exec", "-s", "workspace-write", prompt]))
register_agent_adapter(AgentAdapter("cli:claude", "Claude Code CLI", "claude",
                                    lambda prompt, test: ["claude", "-p", prompt, "--dangerously-skip-permissions"]))
register_agent_adapter(AgentAdapter("cli:gemini", "Gemini CLI", "gemini",
                                    lambda prompt, test: ["gemini", "-p", prompt]))
register_agent_adapter(AgentAdapter("cli:aider", "Aider CLI", "aider",
                                    lambda prompt, test: ["aider", "--yes", "--message", prompt]))
register_agent_adapter(AgentAdapter("cli:agy", "Antigravity CLI (agy)", "agy",
                                    lambda prompt, test: ["agy", "-p", prompt, "--mode", "accept-edits",
                                                          "--output-format", "text"]))


_PLUGIN_RECORDS: list[dict[str, Any]] = []


def reload_agent_plugins() -> list[dict[str, Any]]:
    """Discover installed controls without making plugin errors fatal.

    Plugins are loaded into this Worker process only. The actual control still
    runs as a child process through ``AgentRunner._run_process``. Calling this
    function again is safe for already-loaded backends and lets a reconnect
    pick up a package installed while the Worker was offline.
    """
    global _PLUGIN_RECORDS
    try:
        try:
            from .plugin_loader import load_installed_plugins
        except ImportError:  # pragma: no cover - direct worker.py execution
            from plugin_loader import load_installed_plugins
        already_loaded = {
            backend
            for record in _PLUGIN_RECORDS
            if record.get("status") == "loaded"
            for backend in record.get("backends", [])
        }
        # Keep built-in ids protected while allowing a previously loaded
        # package to refresh its own declaration after an install/update.
        existing_ids = set(AGENT_ADAPTERS) - already_loaded
        _PLUGIN_RECORDS = [record.public() for record in load_installed_plugins(existing_ids=existing_ids)]
    except Exception as exc:  # pragma: no cover - defensive startup boundary
        _PLUGIN_RECORDS = [{"id": "loader", "status": "error", "error": str(exc), "backends": []}]
    return list(_PLUGIN_RECORDS)


def installed_agent_plugins() -> list[dict[str, Any]]:
    """Return non-secret plugin diagnostics for Worker registration/UI."""
    return [{key: value for key, value in item.items() if key != "source"} for item in _PLUGIN_RECORDS]


reload_agent_plugins()


def available_agent_backends() -> list[dict[str, str]]:
    """Return stable metadata for worker registration and the dashboard."""
    return [{"id": "api", "label": "内置 API 号卡池"},
            *({"id": key, "label": value.label} for key, value in AGENT_ADAPTERS.items())]


def _find_cli(executable: str) -> str | None:
    path = shutil.which(executable)
    if path:
        return path
    candidate = Path.home() / ".local" / "bin" / executable
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def probe_backends() -> list[dict[str, Any]]:
    """Report local capabilities without running commands or opening credentials."""
    rows = []
    for item in available_agent_backends():
        key = item["id"]
        adapter = AGENT_ADAPTERS.get(key)
        executable = adapter.executable if adapter else ""
        installed = bool(_find_cli(executable)) if adapter else True
        auth = None
        if key == "cli:codex":
            root = Path.home() / ".codex"
            auth = ("OPENAI_API_KEY" in os.environ or (root / "auth.json").is_file()
                    or (root / "config.toml").is_file())
        elif key == "cli:agy":
            root = Path.home() / ".gemini" / "antigravity-cli"
            auth = (root / "settings.json").is_file() or (root / "jetski_state.pbtxt").is_file()
        available = installed and auth is not False
        reason = "未安装" if not installed else "缺认证" if auth is False else ""
        rows.append(dict(item, kind="cli" if adapter else "api", executable=executable,
                         installed=installed, available=available, auth_ok=auth,
                         status_reason=reason, recommended=key == "cli:codex" and available))
    return rows


def canonical_backend(value: str | None, cli: str | None = None) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"", "internal", "api"}:
        return "api" if raw != "" else ""
    if raw == "cli":
        name = Path(str(cli or "aider")).stem.lower()
        candidate = f"cli:{name}"
        return candidate
    if raw.startswith("cli:"):
        return raw
    return raw if raw in AGENT_ADAPTERS else "api"


class WorkspaceSecurityError(ValueError):
    """Raised when an agent attempts to leave its workspace root."""


def _git(repo: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)


def list_worktrees(repo_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Return parsed worktree records for a repository without mutating it."""
    repo = Path(repo_dir).expanduser().resolve()
    result = _git(repo, "worktree", "list", "--porcelain")
    if result.returncode != 0:
        return []
    rows: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in result.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            if current:
                rows.append(current)
            current = {"path": line[9:], "repo_path": str(repo), "branch": "", "detached": False}
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
        elif line.startswith("branch "):
            current["branch"] = line[7:].removeprefix("refs/heads/")
        elif line == "detached":
            current["detached"] = True
        elif line == "prunable":
            current["prunable"] = True
        elif not line and current:
            rows.append(current)
            current = {}
    return rows


def remove_worktree(repo_dir: str | os.PathLike[str], isolation_id: str, force: bool = False) -> dict[str, Any]:
    """Safely remove an agent worktree, refusing to discard changes by default."""
    repo = Path(repo_dir).expanduser().resolve()
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(isolation_id))[:120] or "task"
    target = (repo.parent / ".agent_worktrees" / safe_id).resolve()
    rows = list_worktrees(repo)
    row = next((item for item in rows if Path(item.get("path", "")).resolve() == target), None)
    if row is None and not target.exists():
        return {"removed": False, "path": str(target), "reason": "not found"}
    if not force and target.exists():
        status = _git(target, "status", "--porcelain")
        ahead = _git(target, "rev-list", "--count", "HEAD", "^" + (row.get("branch") or "HEAD")) if row and row.get("branch") else None
        if status.returncode == 0 and status.stdout.strip():
            raise RuntimeError("worktree has uncommitted changes")
        # A branch with commits not contained by the source HEAD is protected.
        if row and row.get("branch"):
            source_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            branch_head = _git(repo, "rev-parse", row["branch"]).stdout.strip()
            merged = _git(repo, "merge-base", "--is-ancestor", branch_head, source_head)
            if branch_head and merged.returncode != 0:
                raise RuntimeError("worktree has unmerged commits")
    args = ["worktree", "remove"] + (["--force"] if force else []) + [str(target)]
    result = _git(repo, *args)
    _git(repo, "worktree", "prune")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "failed to remove worktree")
    return {"removed": True, "path": str(target)}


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
        self.backend = canonical_backend(os.getenv("AGENT_BACKEND", os.getenv("AGENT_MODE", "api")), os.getenv("AGENT_CLI", "aider"))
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

    @staticmethod
    def list_worktrees(repo_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
        return list_worktrees(repo_dir)

    @staticmethod
    def remove_worktree(repo_dir: str | os.PathLike[str], isolation_id: str, force: bool = False) -> dict[str, Any]:
        return remove_worktree(repo_dir, isolation_id, force=force)

    def safe_cwd(self, subdir: str | os.PathLike[str] | None = None) -> Path:
        if not subdir:
            return self.workspace_root
        return self.safe_path(subdir, must_exist=True)

    def _ensure_git_repo(self, repo_dir: Path) -> None:
        """Ensure every project directory has a local Git repo with an initial commit."""
        if (repo_dir / ".git").exists():
            return
        try:
            init = subprocess.run(["git", "-C", str(repo_dir), "init"], capture_output=True, text=True, timeout=15)
            if init.returncode != 0:
                return
            for key, default_val in (("user.name", "Agent Workbench"), ("user.email", "agent@local.workbench")):
                chk = subprocess.run(["git", "-C", str(repo_dir), "config", "--get", key], capture_output=True, text=True, timeout=10)
                if chk.returncode != 0 or not chk.stdout.strip():
                    subprocess.run(["git", "-C", str(repo_dir), "config", key, default_val], capture_output=True, text=True, timeout=10)
            subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], capture_output=True, text=True, timeout=15)
            subprocess.run(["git", "-C", str(repo_dir), "commit", "--allow-empty", "-m", "chore: init project git repository"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass

    def isolated_cwd(self, subdir: str | os.PathLike[str], isolation_id: str, *, require_branch: bool = False) -> Path:
        """Create a per-subtask worktree or directory under WORKSPACE_ROOT."""
        source = self.safe_cwd(subdir)
        if source != self.workspace_root and not require_branch:
            self._ensure_git_repo(source)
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
            branch = f"agent/{safe_id}"
            existing_branch = _git(source, "show-ref", "--verify", f"refs/heads/{branch}")
            # Reuse an existing branch/worktree when reconnecting a task.
            existing = next((x for x in list_worktrees(source) if Path(x.get("path", "")).resolve() == target), None)
            if existing:
                self._copy_worktree_include(source, target)
                return target
            add_args = ["worktree", "add", "--force", str(target)]
            add_args += [branch] if existing_branch.returncode == 0 else ["-b", branch, "HEAD"]
            completed = subprocess.run(
                ["git", "-C", str(source), *add_args],
                capture_output=True, text=True, timeout=30,
            )
            if completed.returncode == 0:
                self._copy_worktree_include(source, target)
                return target
        except (OSError, subprocess.SubprocessError):
            pass
        if require_branch:
            raise WorkspaceSecurityError("无法创建独立 Git 分支，请检查仓库权限和 HEAD")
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
    def _copy_worktree_include(source: Path, target: Path) -> None:
        """Copy explicitly listed safe templates into a newly-created worktree."""
        include = source / ".worktreeinclude"
        if not include.is_file():
            return
        root = source.resolve()
        for raw in include.read_text(encoding="utf-8", errors="replace").splitlines():
            item = raw.strip()
            if not item or item.startswith("#"):
                continue
            rel = Path(item)
            if rel.is_absolute() or ".." in rel.parts:
                raise WorkspaceSecurityError(f"unsafe .worktreeinclude path: {item}")
            if any(part.startswith(".env") for part in rel.parts):
                raise WorkspaceSecurityError(f"credential file is not allowed in .worktreeinclude: {item}")
            src = (root / rel).resolve()
            if not src.is_relative_to(root) or src.is_symlink():
                raise WorkspaceSecurityError(f"unsafe .worktreeinclude path: {item}")
            if not src.exists():
                continue
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=False)
            else:
                shutil.copy2(src, dst)
        venv = source / ".venv"
        dst_venv = target / ".venv"
        if venv.is_dir() and not dst_venv.exists():
            try:
                dst_venv.symlink_to(venv, target_is_directory=True)
            except OSError:
                pass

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
        *,
        validate: bool = True,
    ) -> int:
        if validate:
            command = self.validate_command(command)
        process_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": sanitized_child_env(),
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
                try:
                    text = line.decode("utf-8")
                except UnicodeDecodeError:
                    text = line.decode("gbk", errors="replace")
                await self._emit(callback, stream, text.rstrip("\r\n"))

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
            async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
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
        async with httpx.AsyncClient(timeout=httpx.Timeout(400.0, connect=15.0), trust_env=False) as client:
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

    def _resolve_task_cwd(self, subdir: str, role: str, isolation_id: str | None) -> Path:
        if isolation_id:
            return self.isolated_cwd(subdir, isolation_id)
        try:
            return self.safe_cwd(subdir)
        except FileNotFoundError:
            if role.lower() in {"planner", "reviewer"}:
                return self.workspace_root
            raise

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
        backend: str | None = None,
        cli: str | None = None,
        callback: LogCallback | None = None,
    ) -> dict[str, Any]:
        """Run a bounded coding/review loop and return a small result object."""
        selected_backend = canonical_backend(backend or self.backend, cli or self.cli)
        cwd = self._resolve_task_cwd(subdir, role, isolation_id)
        if selected_backend.startswith("cli:"):
            return await self._run_cli(task_id, prompt, role, cwd, test_command, callback, backend=selected_backend, cli=cli)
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

    def _build_cli_command(self, prompt: str, test_command: str, backend: str = "", cli: str | None = None) -> str:
        backend_id = canonical_backend(backend or self.backend, cli or self.cli)
        adapter = AGENT_ADAPTERS.get(backend_id)
        if adapter is None:
            # Keep an escape hatch for a local executable configured by older
            # deployments with AGENT_BACKEND=cli and AGENT_CLI=/path/to/tool.
            cli_exe = (cli or self.cli).strip()
            if not cli_exe or "\x00" in cli_exe:
                raise ValueError("AGENT_CLI is invalid")
            args = [cli_exe, prompt]
        else:
            args = adapter.build_args(prompt, test_command)
            if cli:
                # A custom executable may replace a registered executable while
                # retaining the platform's argument contract.
                args[0] = cli
            if backend_id == "cli:agy" and args[0] == "agy":
                args[0] = _find_cli("agy") or "agy"
        if os.name == "nt":
            return subprocess.list2cmdline(args)
        return shlex.join(args)

    async def _run_cli(
        self,
        task_id: str,
        prompt: str,
        role: str,
        cwd: Path,
        test_command: str,
        callback: LogCallback | None,
        *,
        backend: str = "",
        cli: str | None = None,
    ) -> dict[str, Any]:
        self._cancelled.discard(task_id)
        backend_id = canonical_backend(backend or self.backend, cli or self.cli)
        if backend_id not in AGENT_ADAPTERS:
            return {"status": "failed", "exit_code": 127, "output": "未注册的 CLI 后端"}
        command = self._build_cli_command(prompt, test_command, backend=backend, cli=cli)
        captured: list[str] = []

        async def capture_cb(stream: str, line: str) -> None:
            if sum(len(x) for x in captured) < self.max_output_chars:
                captured.append(line)
            await self._emit(callback, stream, line)

        code = await self._run_process(command, cwd, capture_cb, task_id, validate=False)
        output = "\n".join(captured)
        status = "killed" if task_id in self._cancelled else ("completed" if code == 0 else "failed")
        result: dict[str, Any] = {
            "status": status,
            "exit_code": code,
            "role": role,
            "workdir": str(cwd),
            "output": output,
        }
        role_lower = role.lower()
        if role_lower in {"planner", "reviewer"}:
            parsed = self._extract_json(output)
            if isinstance(parsed, dict):
                result.update(parsed)
                if role_lower == "reviewer" and any(k in parsed for k in ("decision", "result", "verdict")):
                    result["status"] = str(parsed.get("decision") or parsed.get("result") or parsed.get("verdict"))
        # Every external Agent invocation receives the same post-run test
        # hook. This keeps reviewer/planner CLI slots observable too, while
        # still allowing an empty test_command for roles that do not need it.
        if test_command and task_id not in self._cancelled:
            test_lines: list[str] = []

            async def test_cb(stream: str, line: str) -> None:
                if sum(len(x) for x in test_lines) < self.max_output_chars:
                    test_lines.append(line)
                await self._emit(callback, stream, line)

            try:
                await self._emit(callback, "agent", f"Running final test command: {test_command}")
                test_code = await self._run_process(test_command, cwd, test_cb, task_id)
                result["test_exit_code"] = test_code
                result["test_output"] = "\n".join(test_lines)
                if test_code != 0:
                    result["status"] = "failed"
                    result["exit_code"] = test_code
            except Exception as exc:
                result["test_exit_code"] = -1
                result["test_output"] = str(exc)
                result["status"] = "failed"
                result["exit_code"] = -1
        if task_id not in self._cancelled:
            try:
                diff = subprocess.run(["git", "-C", str(cwd), "diff", "--no-ext-diff"], capture_output=True, text=True, timeout=30)
                if diff.returncode == 0:
                    result.setdefault("diff", diff.stdout)
            except (OSError, subprocess.SubprocessError):
                pass
        return result
