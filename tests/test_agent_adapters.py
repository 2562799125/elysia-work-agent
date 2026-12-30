"""Tests for the pluggable Agent platform adapters."""
import asyncio
import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from worker.agent_runner import AgentRunner, available_agent_backends, canonical_backend


class AdapterRegistryTests(unittest.TestCase):
    def test_builtin_registry_and_aliases(self):
        ids = [item["id"] for item in available_agent_backends()]
        self.assertEqual(ids, [
            "api", "cli:codebuddy", "cli:codex", "cli:claude", "cli:gemini", "cli:aider", "cli:agy",
        ])
        self.assertEqual(canonical_backend("internal"), "api")
        self.assertEqual(canonical_backend("cli", "codex"), "cli:codex")
        self.assertEqual(canonical_backend("CLI:CLAUDE"), "cli:claude")
        self.assertEqual(canonical_backend("unknown"), "api")

    def test_platform_command_contracts(self):
        runner = AgentRunner(workspace_root=tempfile.mkdtemp())
        prompt = "修复测试中的空指针"
        expected = {
            "cli:codebuddy": ["codebuddy", "-p", prompt, "--permission-mode", "acceptEdits"],
            "cli:codex": ["codex", "exec", "-s", "workspace-write", prompt],
            "cli:claude": ["claude", "-p", prompt, "--dangerously-skip-permissions"],
            "cli:gemini": ["gemini", "-p", prompt],
            "cli:aider": ["aider", "--yes", "--message", prompt],
        }
        for backend, args in expected.items():
            with self.subTest(backend=backend):
                self.assertEqual(shlex.split(runner._build_cli_command(prompt, "pytest -q", backend=backend)), args)

    def test_windows_uses_list2cmdline(self):
        runner = AgentRunner(workspace_root=tempfile.mkdtemp())
        with patch("worker.agent_runner.os.name", "nt"), patch(
            "worker.agent_runner.subprocess.list2cmdline", return_value="WINDOWS_CMD"
        ) as list2cmdline:
            self.assertEqual(runner._build_cli_command("hello world", "pytest", backend="cli:codex"), "WINDOWS_CMD")
        list2cmdline.assert_called_once()


class CliExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_runs_test_collects_output_and_diff(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = AgentRunner(workspace_root=directory)
            runner.backend = "cli:aider"
            calls = []

            async def fake_process(command, cwd, callback, task_id, *, validate=True):
                calls.append(command)
                await callback("stdout", "agent output" if len(calls) == 1 else "2 passed")
                return 0

            runner._run_process = fake_process
            with patch("worker.agent_runner.subprocess.run") as git_diff:
                git_diff.return_value.returncode = 0
                git_diff.return_value.stdout = "diff --git a/app.py b/app.py\n+new line\n"
                result = await runner.run_agent(
                    "task-1", "修改并测试", role="coder", test_command="pytest -q", backend="cli:aider"
                )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["test_exit_code"], 0)
            self.assertEqual(result["test_output"], "2 passed")
            self.assertIn("diff --git", result["diff"])
            self.assertEqual(len(calls), 2)
