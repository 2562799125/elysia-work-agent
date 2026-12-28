"""External MCP planner/reviewer persistence and state-machine coverage."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from master.db import Database
from master.orchestrator import Orchestrator


class ExternalControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self._cleanup)
        self.db = Database(Path(self.tmp.name) / "external.db")
        self.calls = []

        async def dispatch(slot, task_id, kind, payload):
            self.calls.append((slot, task_id, kind, payload))
            return True

        async def emit(event):
            return None

        self.orchestrator = Orchestrator(
            self.db,
            lambda role, idle: [{"slot_id": "coder-1", "role": "coder", "status": "idle"}] if role == "coder" else [],
            dispatch,
            emit,
        )

    async def _cleanup(self):
        self.tmp.cleanup()

    async def test_external_plan_coder_external_review_pass_persists(self):
        pipeline = await self.orchestrator.start_pipeline(
            "external flow", ".", planner_mode="external", reviewer_mode="external"
        )
        self.assertEqual(pipeline["status"], "waiting_planner")
        pipeline = await self.orchestrator.submit_plan(
            pipeline["pipeline_id"],
            [{"title": "Implement", "description": "details", "files": ["a.py"], "acceptance": "tests"}],
        )
        self.assertEqual(pipeline["status"], "coding")
        task_id = next(call[1] for call in self.calls if call[2] == "coder")
        await self.orchestrator.handle_task_done(task_id, "coder-1", "succeeded", 0, {"diff": "+x", "test_output": "ok"})
        self.assertEqual(self.orchestrator.get_pipeline(pipeline["pipeline_id"])["status"], "waiting_review")
        sid = pipeline["subtasks"][0]["subtask_id"]
        result = await self.orchestrator.submit_review(pipeline["pipeline_id"], sid, "PASS", "looks good")
        self.assertEqual(result["status"], "done")
        stored = self.db.get_pipeline(pipeline["pipeline_id"])
        self.assertEqual(stored["subtasks"][0]["description"], "details")
        self.assertEqual(self.db.list_reviews(pipeline["pipeline_id"])[0]["decision"], "PASS")

    async def test_external_review_reject_reworks_until_limit(self):
        pipeline = await self.orchestrator.start_pipeline("reject", ".", max_rounds=2, planner_mode="external", reviewer_mode="external")
        pipeline = await self.orchestrator.submit_plan(pipeline["pipeline_id"], [{"title": "x"}])
        task_id = next(call[1] for call in self.calls if call[2] == "coder")
        await self.orchestrator.handle_task_done(task_id, "coder-1", "succeeded", 0, {"diff": "d"})
        sid = pipeline["subtasks"][0]["subtask_id"]
        await self.orchestrator.submit_review(pipeline["pipeline_id"], sid, "REJECT", "fix")
        self.assertEqual(self.orchestrator.get_pipeline(pipeline["pipeline_id"])["subtasks"][0]["status"], "coding")
        self.assertEqual(self.db.list_reviews(pipeline["pipeline_id"])[0]["feedback"], "fix")

    def test_audit_operator_migrates_and_lists(self):
        self.db.audit("test", task_id="t", operator="mcp")
        self.assertEqual(self.db.list_audit(task_id="t")[0]["operator"], "mcp")

