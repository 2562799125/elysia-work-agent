"""Focused regression coverage for Orca-style worktrees and inline review notes."""
import subprocess
from pathlib import Path

import pytest

from master.db import Database
from worker.agent_runner import AgentRunner, WorkspaceSecurityError, remove_worktree


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def test_named_branch_and_safe_cleanup(tmp_path):
    root = tmp_path / "workspace"; repo = root / "repo"; repo.mkdir(parents=True)
    (repo / "a.txt").write_text("a\n")
    git(repo, "init"); git(repo, "add", "."); git(repo, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-m", "init")
    worktree = AgentRunner(workspace_root=root).isolated_cwd("repo", "job/one")
    assert git(repo, "show-ref", "--verify", "refs/heads/agent/job_one").returncode == 0
    (worktree / "a.txt").write_text("changed\n")
    with pytest.raises(RuntimeError): remove_worktree(repo, "job/one")
    assert remove_worktree(repo, "job/one", force=True)["removed"]


def test_worktreeinclude_rejects_traversal(tmp_path):
    root = tmp_path / "workspace"; repo = root / "repo"; repo.mkdir(parents=True)
    (repo / ".worktreeinclude").write_text("../secret\n")
    with pytest.raises(WorkspaceSecurityError): AgentRunner(workspace_root=root).isolated_cwd("repo", "x")


def test_annotations_lifecycle(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    row = db.create_annotation("p", "s", "src/a.py", 12, "fix this", "alice")
    assert db.list_annotations("p", "s", unresolved_only=True)[0]["comment"] == "fix this"
    assert db.resolve_annotation(row["id"])["resolved"] == 1

