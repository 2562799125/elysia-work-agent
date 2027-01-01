#!/usr/bin/env python3
"""Start Master, optional codex-mac MCP, and mac-codex, mac-gemini, mac-antigravity.

The script intentionally uses subprocesses rather than threads. Each slot has a
separate process and can be replaced later by a worker running on another
computer without changing the master protocol.
"""
from __future__ import annotations

import os
import signal
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MASTER_DIR = ROOT / "master"
WORKER_SCRIPT = ROOT / "worker" / "worker.py"


def _has_gemini_cli() -> bool:
    return bool(shutil.which("gemini"))


def _has_gemini_app() -> bool:
    if sys.platform != "darwin":
        return False
    return (
        Path.home().joinpath("Applications", "Gemini.app").is_dir()
        or Path(chr(47), "Applications", "Gemini.app").is_dir()
    )


def load_env() -> None:
    """Match Master precedence: process environment, root .env, master/.env."""
    for env_file in (ROOT / ".env", MASTER_DIR / ".env"):
        if not env_file.is_file():
            continue
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> int:
    load_env()
    token = os.getenv("HUB_TOKEN", "")
    if not token:
        print("HUB_TOKEN 未配置，请在项目根目录 .env 或 master/.env 中设置。", file=sys.stderr)
        return 2
    host = os.getenv("HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "localhost", "::1"} and token.strip().lower() in {"change-me", "changeme", "default", "secret", "123456"}:
        print("拒绝在非本机地址上使用弱占位 HUB_TOKEN，请先生成随机密钥（例如 openssl rand -hex 24）。", file=sys.stderr)
        return 2
    port = int(os.getenv("PORT", "8000"))
    connect_host = os.getenv("MASTER_CONNECT_HOST", "127.0.0.1" if host in {"0.0.0.0", "::"} else host)
    master_http = os.getenv("MASTER_HTTP_URL", f"http://{connect_host}:{port}")
    worker_ws = os.getenv("MASTER_WORKER_WS", master_http.replace("http://", "ws://").replace("https://", "wss://") + "/ws/worker")
    workspace = Path(os.getenv("LOCAL_WORKSPACE", str(ROOT))).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("WORKSPACE_ROOT", str(workspace))
    processes: list[subprocess.Popen[bytes]] = []

    master_cmd = [sys.executable, "-m", "uvicorn", "master.main:app", "--host", host, "--port", str(port)]
    print("启动 Master:", " ".join(master_cmd))
    processes.append(subprocess.Popen(master_cmd, cwd=str(ROOT), env=env))
    if env.get("CODEX_MAC_TOKEN", "").strip():
        print("启动本机 codex-mac MCP")
        processes.append(subprocess.Popen(
            [sys.executable, str(ROOT / "mac_mcp" / "codex_mac_server.py")],
            cwd=str(ROOT), env=env,
        ))
    else:
        print("未配置 CODEX_MAC_TOKEN，跳过本机 codex-mac MCP，工作台继续启动。")
    time.sleep(float(os.getenv("LOCAL_START_DELAY", "1.5")))

    slots = [
        ("mac-codex", "coder", "cli:codex"),
    ]
    has_gemini_cli = _has_gemini_cli()
    if has_gemini_cli or _has_gemini_app():
        slots.append(("mac-gemini", "reviewer", "cli:gemini" if has_gemini_cli else "api"))
    else:
        print("未检测到 Gemini CLI 或 Gemini.app，跳过 mac-gemini。")
    slots.append(("mac-antigravity", "planner", "cli:agy"))
    for slot_id, role, backend in slots:
        slot_env = env.copy()
        slot_env.pop("CODEX_MAC_TOKEN", None)
        slot_env["AGENT_BACKEND"] = backend
        cmd = [sys.executable, str(WORKER_SCRIPT), "--master", worker_ws,
               "--slot-id", slot_id, "--role", role, "--workspace", str(workspace),
               "--host-name", socket.gethostname()]
        print("启动 Worker:", slot_id, f"[backend={backend}]")
        processes.append(subprocess.Popen(cmd, cwd=str(ROOT), env=slot_env))

    def stop(*_: object) -> None:
        print("正在停止本地 Master、MCP 和 Worker…")
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        deadline = time.time() + 5
        for process in processes:
            if process.poll() is None:
                try:
                    process.wait(timeout=max(0.1, deadline - time.time()))
                except subprocess.TimeoutExpired:
                    process.kill()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        while True:
            dead = [p for p in processes if p.poll() is not None]
            if dead:
                stop()
                return max((p.returncode or 0) for p in dead)
            time.sleep(1)
    except KeyboardInterrupt:
        stop()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
