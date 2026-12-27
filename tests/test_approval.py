"""Approval state-machine tests independent of WebSocket transport."""
import tempfile
import unittest
from pathlib import Path

from master.db import Database
from master.orchestrator import Orchestrator


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self._cleanup)
        self.db = Database(Path(self.tmp.name) / "approval.db")
        self.calls = []
        self.events = []

        def find_slots(role, idle_only=True):
            return [{"slot_id": f"{role}-1", "role": role, "status": "idle"}]

        async def dispatch(slot, task_id, kind, payload):
            self.calls.append((slot["slot_id"], task_id, kind, payload))
            return True

        async def emit(event):
            self.events.append(event)

        self.orchestrator = Orchestrator(self.db, find_slots, dispatch, emit)

    async def _cleanup(self):
        self.tmp.cleanup()

    async def test_pre_execution_approval_pauses_and_approve_resumes(self):
        pipeline = await self.orchestrator.start_pipeline(
            "执行危险发布命令", ".", "pytest -q", require_approval=True
        )
        planner_task = self.orchestrator.pipelines[pipeline["pipeline_id"]]["planner_task_id"]
        await self.orchestrator.handle_task_done(
            planner_task, "planner-1", "succeeded", 0,
            {"subtasks": [{"title": "修改发布脚本", "files": ["deploy.sh"], "acceptance": "测试通过"}]},
        )
        self.assertEqual(self.orchestrator.pipelines[pipeline["pipeline_id"]]["status"], "waiting_approval")
        approvals = self.orchestrator.list_approvals()
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["kind"], "pre_execution")
        self.assertTrue(any(event["type"] == "approval_required" for event in self.events))

        resolved = await self.orchestrator.resolve_approval(approvals[0]["subtask_id"], "approve")
        self.assertEqual(resolved["status"], "approve")
        self.assertEqual(self.orchestrator.pipelines[pipeline["pipeline_id"]]["status"], "coding")
        self.assertTrue(any(call[2] == "coder" for call in self.calls))
        self.assertEqual(self.orchestrator.list_approvals(), [])

    async def test_rework_feedback_and_terminate_are_recorded(self):
        pipeline = await self.orchestrator.start_pipeline("需要人工审查", ".", require_approval=True)
        planner_task = self.orchestrator.pipelines[pipeline["pipeline_id"]]["planner_task_id"]
        await self.orchestrator.handle_task_done(
            planner_task, "planner-1", "succeeded", 0,
            {"subtasks": [{"title": "受控修改", "files": ["a.py"]}]},
        )
        subtask_id = self.orchestrator.list_approvals()[0]["subtask_id"]
        result = await self.orchestrator.resolve_approval(subtask_id, "rework", "先补充回归测试")
        self.assertEqual(result["status"], "rework")
        subtask = self.orchestrator.pipelines[pipeline["pipeline_id"]]["subtasks"][0]
        self.assertEqual(subtask["review_feedback"], "先补充回归测试")

        pipeline2 = await self.orchestrator.start_pipeline("需要终止", ".", require_approval=True)
        planner2 = self.orchestrator.pipelines[pipeline2["pipeline_id"]]["planner_task_id"]
        await self.orchestrator.handle_task_done(
            planner2, "planner-1", "succeeded", 0,
            {"subtasks": [{"title": "终止项", "files": []}]},
        )
        sid2 = self.orchestrator.list_approvals()[0]["subtask_id"]
        await self.orchestrator.resolve_approval(sid2, "terminate", "人工停止")
        self.assertEqual(self.orchestrator.pipelines[pipeline2["pipeline_id"]]["status"], "failed")
        self.assertEqual(self.orchestrator.pipelines[pipeline2["pipeline_id"]]["subtasks"][0]["status"], "failed")
