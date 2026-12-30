"""Persistent interactive terminals. The network only selects a backend ID."""
from __future__ import annotations

import asyncio
import codecs
import errno
import inspect
import os
import re
import signal
import struct
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .agent_runner import _find_cli, probe_backends
else:
    from agent_runner import _find_cli, probe_backends

WINDOWS = os.name == "nt"
if not WINDOWS:
    import fcntl
    import pty
    import termios

CLI_NAMES = ("codex", "claude", "gemini", "codebuddy", "aider", "agy")
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[@-Z\\-_])")
SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|KEY|AUTH|COOKIE|PROXY|DATABASE_URL|^HUB_|^CODEX_MAC_", re.I)


def commands():
    result = {}
    for row in probe_backends():
        name = row.get("executable")
        if (name in CLI_NAMES and row["id"] == "cli:" + name
                and row["installed"] and row["available"]):
            path = _find_cli(name)
            if path and os.path.isabs(path):
                result[row["id"]] = [path]
    if os.getenv("AGENT_PTY_ALLOW_SHELL") == "1":
        result["shell"] = ([os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), "/D"]
                           if os.name == "nt" else ["/bin/sh", "-i"])
    return result


def dimensions(cols, rows):
    if any(type(n) is not int or not 1 <= n <= 1000 for n in (cols, rows)):
        raise ValueError("invalid terminal size")
    return struct.pack("HHHH", rows, cols, 0, 0)


@dataclass
class Terminal:
    state: dict
    proc: object = None
    fd: int | None = None
    win: bool = False
    task: asyncio.Task | None = None
    stopping: bool = False


async def ready(fd, writing=False):
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    add = loop.add_writer if writing else loop.add_reader
    remove = loop.remove_writer if writing else loop.remove_reader
    add(fd, lambda: future.done() or future.set_result(None))
    try:
        await future
    finally:
        remove(fd)


async def emit(callback, *values):
    if callback:
        result = callback(*values)
        if inspect.isawaitable(result):
            await result


class LivePtyManager:
    def __init__(self, callback, workspace_root, state_callback=None, strip_ansi=False):
        self.root = Path(workspace_root).resolve()
        self.callback = callback
        self.state_callback = state_callback
        self.strip_ansi = strip_ansi
        self.sessions = {}
        self.default = None
        self.last = {"status": "stopped", "session_id": None}

    def status(self, session_id=None):
        term = self.sessions.get(session_id or self.default)
        if term:
            return term.state.copy()
        if not session_id or session_id == self.last["session_id"]:
            return self.last.copy()
        return {"status": "stopped", "session_id": session_id}

    async def start(self, session_id, command_argv, cwd, env, cols=120, rows=32, *, branch=""):
        size = dimensions(cols, rows)
        backend = next((k for k, v in commands().items() if v == command_argv), None)
        cwd = Path(cwd).resolve(strict=True)
        if not backend or not cwd.is_dir() or not cwd.is_relative_to(self.root):
            raise ValueError("unapproved PTY command or directory")
        if not session_id or session_id in self.sessions:
            raise ValueError("invalid or duplicate session")
        safe = {k: v for k, v in env.items() if not SECRET.search(k)}
        safe.update(TERM="xterm-256color", COLUMNS=str(cols), LINES=str(rows))
        term = Terminal(dict(session_id=session_id, backend=backend, cwd=str(cwd),
                             branch=branch, status="starting", exit_code=None))
        self.sessions[session_id] = term
        self.default = session_id
        try:
            if WINDOWS:
                try:
                    from winpty import PtyProcess
                    term.proc = await asyncio.to_thread(PtyProcess.spawn, command_argv,
                                                        cwd=str(cwd), env=safe, dimensions=(rows, cols))
                    term.win = True
                except (ImportError, OSError, RuntimeError, TypeError):
                    term.proc = await asyncio.create_subprocess_exec(
                        *command_argv, cwd=cwd, env=safe, stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            else:
                term.fd, slave = pty.openpty()
                try:
                    os.set_blocking(term.fd, False)
                    fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
                    # Acquire a controlling terminal without preexec_fn in a threaded worker.
                    setup = ("import os,sys,fcntl,termios;fcntl.ioctl(0,termios.TIOCSCTTY,0);"
                             "os.execv(sys.argv[1],sys.argv[1:])")
                    term.proc = await asyncio.create_subprocess_exec(
                        sys.executable, "-I", "-S", "-c", setup, *command_argv, cwd=cwd,
                        env=safe, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
                finally:
                    os.close(slave)
            term.state.update(status="running", transport="winpty" if term.win else
                              "pty" if term.fd is not None else "pipe")
            await emit(self.state_callback, term.state.copy())
            term.task = asyncio.create_task(self._pump(term))
            return term.state.copy()
        except BaseException:
            await self._finish(term, True)
            raise

    async def _read(self, term):
        if term.win:
            try:
                return await asyncio.to_thread(term.proc.read, 4096)
            except EOFError:
                return ""
        if term.fd is None:
            return await term.proc.stdout.read(8192)
        while True:
            try:
                return os.read(term.fd, 8192)
            except BlockingIOError:
                await ready(term.fd)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    return b""
                raise

    async def _pump(self, term):
        decoder = codecs.getincrementaldecoder("utf8")("replace")
        failed = False
        pending = ""
        cursor_row = painted_row = None

        def transcript(text):
            # Defer cursor moves until the CLI actually paints text. Screen
            # clearing often visits every row without printing anything.
            nonlocal cursor_row, painted_row
            parts = []
            start = 0
            def paint(fragment):
                nonlocal painted_row
                if cursor_row and cursor_row != painted_row:
                    if not fragment.strip(" "):
                        return
                    parts.append("\n")
                    painted_row = cursor_row
                parts.append(fragment)

            for match in ANSI.finditer(text):
                paint(text[start:match.start()])
                pos = re.fullmatch(r"\x1b\[(\d+);\d+[Hf]", match[0])
                if pos:
                    cursor_row = pos[1]
                start = match.end()
            paint(text[start:])
            return "".join(parts)

        try:
            while True:
                data = await self._read(term)
                chunk = data if term.win else decoder.decode(data, final=not data)
                if chunk:
                    text = pending + chunk
                    pending = ""
                    idx = text.rfind("\x1b")
                    if idx >= 0 and len(text)-idx < 4096 and not ANSI.match(text, idx):
                        pending, text = text[idx:], text[:idx]
                    if term.fd is not None and "\x1b[6n" in text:
                        # A transcript has no hardware cursor. Answer terminal position probes.
                        with suppress(BlockingIOError):
                            os.write(term.fd, b"\x1b[1;1R")
                    clean = transcript(text)
                    await emit(self.callback, term.state["session_id"],
                               clean if self.strip_ansi else chunk, clean)
                if not data:
                    break
                await asyncio.sleep(0)
        except Exception:
            failed = True
        finally:
            await self._finish(term, failed)

    async def _finish(self, term, failed):
        term.state["status"] = "closing"
        proc = term.proc
        code = None
        if term.fd is not None:
            os.close(term.fd)
        if proc is not None:
            if term.win:
                with suppress(Exception):
                    await asyncio.to_thread(proc.close, force=True)
                    code = proc.exitstatus
            else:
                if proc.returncode is None and not term.stopping:
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(proc.wait(), .25)
                with suppress(ProcessLookupError):
                    if term.fd is not None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except PermissionError:
                            # Some macOS sandboxes deny group signals even after HUP.
                            if proc.returncode is None:
                                proc.kill()
                    elif proc.returncode is None:
                        proc.kill()
                code = await proc.wait()
        sid = term.state["session_id"]
        self.sessions.pop(sid, None)
        if self.default == sid:
            self.default = next(reversed(self.sessions), None)
        error = not term.stopping and (failed or code not in (0, None))
        self.last = dict(term.state, status="failed" if error else "stopped", exit_code=code)
        with suppress(Exception):
            await emit(self.state_callback, self.last.copy())

    async def write(self, session_id, data):
        term = self.sessions[session_id or self.default]
        if term.win:
            await asyncio.to_thread(term.proc.write, data)
        elif term.fd is None:
            term.proc.stdin.write(data.encode())
            await term.proc.stdin.drain()
        else:
            buf = memoryview(data.encode())
            while buf:
                try:
                    buf = buf[os.write(term.fd, buf):]
                except BlockingIOError:
                    await ready(term.fd, True)

    async def resize(self, session_id, cols, rows):
        size = dimensions(cols, rows)
        term = self.sessions[session_id or self.default]
        if term.win:
            await asyncio.to_thread(term.proc.setwinsize, rows, cols)
        elif term.fd is not None:
            fcntl.ioctl(term.fd, termios.TIOCSWINSZ, size)

    async def stop(self, session_id=None):
        term = self.sessions.get(session_id or self.default)
        if term and term.task:
            already = term.stopping
            term.stopping = True
            # Let a freshly scheduled pump enter its try/finally before cancellation.
            await asyncio.sleep(0)
            if not already and term.state["status"] == "running":
                term.task.cancel()
            with suppress(asyncio.CancelledError):
                await term.task

    async def close_all(self):
        await asyncio.gather(*(self.stop(sid) for sid in list(self.sessions)))
