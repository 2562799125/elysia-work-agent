"""Regression checks for launcher configuration and per-task file tools."""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from master.db import Database
import start_local
from worker.agent_runner import AgentRunner, WorkspaceSecurityError


class LauncherTests(unittest.TestCase):
    def test_env_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master = root / "master"
            master.mkdir()
            with patch.multiple(start_local, ROOT=root, MASTER_DIR=master), patch.dict(os.environ, clear=True):
                (root / ".env").write_text('HUB_TOKEN="root=value"\nPORT=8100\n')
                start_local.load_env()
                self.assertEqual(os.environ["HUB_TOKEN"], "root=value")

                (master / ".env").write_text("HUB_TOKEN=secondary\nPORT=8200\nAGENT_MODEL=model-a\n")
                os.environ.clear()
                os.environ["PORT"] = "8300"
                start_local.load_env()
                self.assertEqual(os.environ["PORT"], "8300")
                self.assertEqual(os.environ["HUB_TOKEN"], "root=value")
                self.assertEqual(os.environ["AGENT_MODEL"], "model-a")

                (root / ".env").unlink()
                os.environ.clear()
                start_local.load_env()
                self.assertEqual(os.environ["HUB_TOKEN"], "secondary")


class TaskPersistenceTests(unittest.TestCase):
    def test_task_result_survives_database_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.db"
            db = Database(path)
            task_id = db.create_task("slot-1", "agent:coder", task_id="task-1", status="running")
            db.update_task(task_id, status="succeeded", exit_code=0, result='{"diff":"+line"}')
            reloaded = Database(path)
            self.assertEqual(reloaded.get_task(task_id)["result"], '{"diff":"+line"}')


class AgentFileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "workspace"
        self.runner = AgentRunner(workspace_root=self.root)
        self.runner.backend = "api"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "code.txt").write_text("original\n")

    def test_containment(self):
        safe = self.runner.safe_path
        self.assertEqual(safe("repo/code.txt"), self.repo / "code.txt")
        self.assertEqual(safe("code.txt", base_dir="repo", must_exist=True), self.repo / "code.txt")
        for path in ("../other.txt", self.root / "other.txt", self.root.parent / "outside"):
            with self.subTest(path=path), self.assertRaises(WorkspaceSecurityError):
                safe(path, base_dir=self.repo)
        with self.assertRaises(WorkspaceSecurityError):
            safe("file", base_dir=self.root.parent)
        with self.assertRaises(FileNotFoundError):
            safe("missing", base_dir=self.repo, must_exist=True)

    def test_symlinks_cannot_redirect_file_tools(self):
        sibling = self.root / "sibling"
        sibling.mkdir()
        (sibling / "other.txt").write_text("private")
        try:
            (self.repo / "link").symlink_to(sibling, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        with self.assertRaises(WorkspaceSecurityError):
            self.runner.safe_path("link/other.txt", base_dir=self.repo)
        with patch("worker.agent_runner.subprocess.run", side_effect=FileNotFoundError):
            copy = self.runner.isolated_cwd("repo", "isolated")
        with self.assertRaises(WorkspaceSecurityError):
            self.runner.safe_path("link/other.txt", base_dir=copy)

    async def test_actions_without_isolation_still_use_the_selected_subdirectory(self):
        self.runner._chat = AsyncMock(side_effect=[
            '{"action":"read","path":"code.txt"}',
            '{"action":"write","path":"new/output.txt","content":"ok"}',
            '{"action":"done"}',
        ])
        await self.runner.run_agent("task", "edit", subdir="repo")
        self.assertIn("original", self.runner._chat.call_args.args[0][3]["content"])
        self.assertEqual((self.repo / "new/output.txt").read_text(), "ok")
        self.assertFalse((self.root / "new").exists())

    @unittest.skipUnless(shutil.which("git"), "Git required for real worktrees")
    async def test_two_coders_edit_and_read_only_their_own_worktree(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

        git("init")
        git("add", "code.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-m", "fixture")

        async def code(name):
            runner = AgentRunner(workspace_root=self.root)
            runner.backend = "api"
            runner._chat = AsyncMock(side_effect=[
                json.dumps([{"action": "write", "path": "code.txt", "content": name + "\n"},
                            {"action": "read", "path": "code.txt"}]),
                '{"action":"done"}',
            ])
            output = []
            result = await runner.run_agent(
                name, "edit", subdir="repo", isolation_id=name,
                test_command="git diff --name-only",
                callback=lambda stream, line: output.append((stream, line)),
            )
            workdir = Path(result["workdir"])
            self.assertTrue((workdir / ".git").is_file())
            self.assertEqual((workdir / "code.txt").read_text(), name + "\n")
            observation = runner._chat.call_args.args[0][-1]["content"]
            self.assertIn(f"READ code.txt\n{name}\n", observation)
            self.assertEqual(result["test_exit_code"], 0)
            self.assertIn(("stdout", "code.txt"), output)
            self.assertIn(f"+{name}\n", result["diff"])
            return workdir

        a, b = await asyncio.gather(code("coder-a"), code("coder-b"))
        self.assertNotEqual(a, b)
        self.assertEqual((self.repo / "code.txt").read_text(), "original\n")
        self.assertFalse((self.root / "code.txt").exists())
