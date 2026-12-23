"""Pipeline orchestration for planner, coder and reviewer slots.

The orchestrator is deliberately transport agnostic. ``main.py`` supplies a
slot finder, an agent-task dispatcher and a dashboard event emitter. This
keeps the state machine testable without a running WebSocket server and lets a
worker be moved from the local machine to another Tailscale host unchanged.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable, Optional


def _json_from_text(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    text = str(value or "").strip()
    if not text:
        return {}
    candidates = [text]
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.I | re.S)
    candidates.extend(fenced)
    for candidate in candidates:
        try:
            return json.loads(candidate.strip())
        except Exception:
            continue
    # Permit a JSON object embedded in a short explanatory answer.
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass
    return {"raw": text}


class Orchestrator:
    def __init__(
        self,
        db: Any,
        find_slots: Callable[[str, bool], list[dict[str, Any]]],
        dispatch_agent: Callable[[dict[str, Any], str, str, dict[str, Any]], Awaitable[bool]],
        emit: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        self.db = db
        self.find_slots = find_slots
        self.dispatch_agent = dispatch_agent
        self.emit = emit
        self.pipelines: dict[str, dict[str, Any]] = {}
        self.assignments: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()

    async def start_pipeline(
        self,
        requirement: str,
        repo_path: str,
        test_command: str = "pytest",
        max_rounds: int = 3,
        model: str = "",
    ) -> dict[str, Any]:
        requirement = str(requirement or "").strip()
        if not requirement:
            raise ValueError("requirement is required")
        pipeline_id = uuid.uuid4().hex
        pipeline = {
            "pipeline_id": pipeline_id,
            "requirement": requirement,
            "repo_path": str(repo_path or ""),
            "test_command": str(test_command or "pytest"),
            "max_rounds": max(1, min(int(max_rounds or 3), 20)),
            "model": str(model or "").strip(),
            "status": "planning",
            "created_at": time.time(),
            "updated_at": time.time(),
            "planner_task_id": None,
            "subtasks": [],
            "error": None,
        }
        async with self.lock:
            self.pipelines[pipeline_id] = pipeline
            self.db.create_pipeline(
                pipeline["requirement"], pipeline["repo_path"], pipeline["test_command"],
                pipeline["max_rounds"], pipeline_id=pipeline_id, model=pipeline["model"],
            )
            await self._emit_pipeline(pipeline)
            await self._assign_planner(pipeline)
        return self.public_pipeline(pipeline)

    async def _assign_planner(self, pipeline: dict[str, Any]) -> bool:
        slots = self.find_slots("planner", True)
        if not slots:
            pipeline["status"] = "waiting_planner"
            pipeline["error"] = "no idle planner slot"
            await self._save_emit(pipeline)
            return False
        task_id = f"{pipeline['pipeline_id']}-planner-{uuid.uuid4().hex[:8]}"
        payload = {
            "kind": "planner",
            "pipeline_id": pipeline["pipeline_id"],
            "requirement": pipeline["requirement"],
            "repo_path": pipeline["repo_path"],
            "test_command": pipeline["test_command"],
            "model": pipeline.get("model", ""),
        }
        self.assignments[task_id] = {"pipeline_id": pipeline["pipeline_id"], "kind": "planner", "slot_id": slots[0]["slot_id"]}
        if not await self.dispatch_agent(slots[0], task_id, "planner", payload):
            self.assignments.pop(task_id, None)
            pipeline["status"] = "waiting_planner"
            await self._save_emit(pipeline)
            return False
        pipeline["planner_task_id"] = task_id
        pipeline["status"] = "planning"
        await self._save_emit(pipeline)
        return True

    async def handle_task_done(
        self,
        task_id: str,
        slot_id: str,
        status: str,
        exit_code: int | None,
        result: Any = None,
        output: str = "",
    ) -> None:
        async with self.lock:
            assignment = self.assignments.pop(task_id, None)
            if not assignment:
                return
            pipeline = self.pipelines.get(assignment["pipeline_id"])
            if not pipeline:
                return
            kind = assignment["kind"]
            if kind == "planner":
                await self._planner_done(pipeline, status, exit_code, result if result is not None else output)
            elif kind == "coder":
                await self._coder_done(pipeline, assignment, status, exit_code, result if result is not None else output)
            elif kind == "reviewer":
                await self._reviewer_done(pipeline, assignment, status, exit_code, result if result is not None else output)

    async def on_slot_available(self, slot_id: str) -> None:
        async with self.lock:
            for pipeline in list(self.pipelines.values()):
                if pipeline.get("status") in {"done", "failed"}:
                    continue
                await self._schedule_pipeline(pipeline)

    async def _planner_done(self, pipeline: dict[str, Any], status: str, exit_code: int | None, result: Any) -> None:
        if status not in {"succeeded", "success", "done", "completed"} or (exit_code not in (None, 0)):
            pipeline["status"] = "failed"
            pipeline["error"] = f"planner failed: {result}"
            await self._save_emit(pipeline)
            return
        parsed = _json_from_text(result)
        raw_tasks = parsed.get("subtasks") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raw_tasks = [{
                "title": "Implement and test the requested change",
                "description": pipeline["requirement"],
                "files": [],
                "acceptance": f"Run {pipeline['test_command']} successfully",
            }]
        pipeline["subtasks"] = []
        for index, item in enumerate(raw_tasks):
            if not isinstance(item, dict):
                item = {"title": str(item)}
            subtask_id = f"{pipeline['pipeline_id']}-sub-{index + 1}"
            subtask = {
                "subtask_id": subtask_id,
                "pipeline_id": pipeline["pipeline_id"],
                "title": item.get("title") or f"Subtask {index + 1}",
                "description": item.get("description") or item.get("goal") or "",
                "files": item.get("files") or item.get("responsible_files") or [],
                "acceptance": item.get("acceptance") or item.get("acceptance_criteria") or "",
                "status": "pending",
                "attempt": 0,
                "coder_slot_id": None,
                "active_task_id": None,
                "diff": "",
                "test_output": "",
                "review_feedback": "",
            }
            pipeline["subtasks"].append(subtask)
            self.db.create_subtask(subtask["pipeline_id"], subtask["title"], subtask["files"], subtask["acceptance"], "coder", subtask["subtask_id"])
        pipeline["status"] = "coding"
        pipeline["error"] = None
        await self._save_emit(pipeline)
        await self._schedule_pipeline(pipeline)

    async def _coder_done(self, pipeline: dict[str, Any], assignment: dict[str, Any], status: str, exit_code: int | None, result: Any) -> None:
        subtask = self._subtask(pipeline, assignment.get("subtask_id"))
        if not subtask:
            return
        parsed = _json_from_text(result)
        if not isinstance(parsed, dict):
            parsed = {"raw": str(result)}
        subtask["diff"] = parsed.get("diff") or parsed.get("git_diff") or parsed.get("raw") or ""
        subtask["test_output"] = parsed.get("test_output") or parsed.get("tests") or ""
        subtask["coder_result"] = parsed
        if status not in {"succeeded", "success", "done", "completed"} or exit_code not in (None, 0):
            subtask["attempt"] = int(subtask.get("attempt") or 0) + 1
            subtask["status"] = "rework" if subtask["attempt"] < pipeline["max_rounds"] else "failed"
            subtask["review_feedback"] = f"Coder failed with exit code {exit_code}: {result}"
        else:
            subtask["status"] = "reviewing"
        subtask["active_task_id"] = None
        self.db.update_subtask(subtask["subtask_id"], **subtask)
        pipeline["status"] = "reviewing"
        await self._save_emit(pipeline)
        await self._schedule_pipeline(pipeline)

    async def _reviewer_done(self, pipeline: dict[str, Any], assignment: dict[str, Any], status: str, exit_code: int | None, result: Any) -> None:
        subtask = self._subtask(pipeline, assignment.get("subtask_id"))
        if not subtask:
            return
        parsed = _json_from_text(result)
        if not isinstance(parsed, dict):
            parsed = {"raw": str(result)}
        decision = str(parsed.get("decision") or parsed.get("result") or parsed.get("verdict") or "").upper()
        raw = str(parsed.get("raw") or result or "")
        passed = decision == "PASS" or ("PASS" in raw.upper() and "REJECT" not in raw.upper())
        feedback = parsed.get("feedback") or parsed.get("reason") or parsed.get("comments") or raw
        self.db.add_review(pipeline["pipeline_id"], subtask["subtask_id"], int(subtask.get("attempt", 0)), "PASS" if passed else "REJECT", str(feedback), parsed)
        subtask["active_task_id"] = None
        if passed and status in {"succeeded", "success", "done", "completed"}:
            subtask["status"] = "done"
            subtask["review_feedback"] = str(feedback)
        else:
            subtask["attempt"] = int(subtask.get("attempt") or 0) + 1
            subtask["review_feedback"] = str(feedback)
            subtask["status"] = "rework" if subtask["attempt"] < pipeline["max_rounds"] else "failed"
        self.db.update_subtask(subtask["subtask_id"], **subtask)
        await self._save_emit(pipeline)
        await self._schedule_pipeline(pipeline)

    async def _schedule_pipeline(self, pipeline: dict[str, Any]) -> None:
        # First fill coding/rework slots in parallel.
        for subtask in pipeline.get("subtasks", []):
            if subtask.get("status") not in {"pending", "rework"} or subtask.get("active_task_id"):
                continue
            candidate_files = {str(x) for x in (subtask.get("files") or [])}
            occupied_files: set[str] = set()
            for other in pipeline.get("subtasks", []):
                if other is subtask or other.get("status") not in {"coding", "reviewing", "reviewing_active"}:
                    continue
                occupied_files.update(str(x) for x in (other.get("files") or []))
            if candidate_files and occupied_files.intersection(candidate_files):
                # Planner declared overlapping files. Keep this subtask queued
                # until the first change has passed review, avoiding concurrent
                # edits to the same source file.
                continue
            slots = self.find_slots("coder", True)
            used = {x.get("slot_id") for x in self.assignments.values() if x.get("pipeline_id") == pipeline["pipeline_id"]}
            slots = [slot for slot in slots if slot.get("slot_id") not in used]
            if not slots:
                break
            slot = slots[0]
            task_id = f"{subtask['subtask_id']}-coder-{uuid.uuid4().hex[:8]}"
            payload = {
                "kind": "coder",
                "pipeline_id": pipeline["pipeline_id"],
                "subtask": subtask,
                "requirement": pipeline["requirement"],
                "repo_path": pipeline["repo_path"],
                "test_command": pipeline["test_command"],
                "model": pipeline.get("model", ""),
                "feedback": subtask.get("review_feedback", ""),
            }
            self.assignments[task_id] = {"pipeline_id": pipeline["pipeline_id"], "kind": "coder", "subtask_id": subtask["subtask_id"], "slot_id": slot["slot_id"]}
            if await self.dispatch_agent(slot, task_id, "coder", payload):
                subtask["status"] = "coding"
                subtask["coder_slot_id"] = slot["slot_id"]
                subtask["active_task_id"] = task_id
                self.db.update_subtask(subtask["subtask_id"], **subtask)
            else:
                self.assignments.pop(task_id, None)
        # Then give completed coder output to an idle reviewer.
        for subtask in pipeline.get("subtasks", []):
            if subtask.get("status") != "reviewing" or subtask.get("active_task_id"):
                continue
            slots = self.find_slots("reviewer", True)
            used = {x.get("slot_id") for x in self.assignments.values() if x.get("pipeline_id") == pipeline["pipeline_id"]}
            slots = [slot for slot in slots if slot.get("slot_id") not in used]
            if not slots:
                break
            slot = slots[0]
            task_id = f"{subtask['subtask_id']}-review-{uuid.uuid4().hex[:8]}"
            payload = {
                "kind": "reviewer",
                "pipeline_id": pipeline["pipeline_id"],
                "requirement": pipeline["requirement"],
                "subtask": subtask,
                "diff": subtask.get("diff", ""),
                "test_output": subtask.get("test_output", ""),
                "repo_path": pipeline["repo_path"],
                "model": pipeline.get("model", ""),
            }
            self.assignments[task_id] = {"pipeline_id": pipeline["pipeline_id"], "kind": "reviewer", "subtask_id": subtask["subtask_id"], "slot_id": slot["slot_id"]}
            if await self.dispatch_agent(slot, task_id, "reviewer", payload):
                subtask["status"] = "reviewing_active"
                subtask["active_task_id"] = task_id
                self.db.update_subtask(subtask["subtask_id"], **subtask)
            else:
                self.assignments.pop(task_id, None)
        if pipeline.get("subtasks") and all(x.get("status") == "done" for x in pipeline["subtasks"]):
            pipeline["status"] = "done"
        elif any(x.get("status") == "failed" for x in pipeline.get("subtasks", [])) and not any(x.get("status") in {"coding", "reviewing", "reviewing_active", "pending", "rework"} for x in pipeline.get("subtasks", [])):
            pipeline["status"] = "failed"
        await self._save_emit(pipeline)

    def _subtask(self, pipeline: dict[str, Any], subtask_id: Optional[str]) -> Optional[dict[str, Any]]:
        return next((x for x in pipeline.get("subtasks", []) if x.get("subtask_id") == subtask_id), None)

    async def _save_emit(self, pipeline: dict[str, Any]) -> None:
        pipeline["updated_at"] = time.time()
        self.db.update_pipeline(pipeline["pipeline_id"], status=pipeline.get("status", ""), error=pipeline.get("error"), plan_json={"subtasks": pipeline.get("subtasks", [])})
        await self._emit_pipeline(pipeline)

    async def _emit_pipeline(self, pipeline: dict[str, Any]) -> None:
        await self.emit({"type": "pipeline_update", "pipeline": self.public_pipeline(pipeline)})

    @staticmethod
    def public_pipeline(pipeline: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in pipeline.items() if k not in {"_internal"}}

    def get_pipeline(self, pipeline_id: str) -> Optional[dict[str, Any]]:
        pipeline = self.pipelines.get(pipeline_id)
        if pipeline:
            return self.public_pipeline(pipeline)
        row = self.db.get_pipeline(pipeline_id)
        return row

    def list_pipelines(self, limit: int = 100) -> list[dict[str, Any]]:
        persisted = []
        for row in self.db.list_pipelines(limit=limit):
            persisted.append(self.db.get_pipeline(row.get("pipeline_id")) or row)
        by_id = {x.get("pipeline_id"): x for x in persisted}
        for pipeline in self.pipelines.values():
            by_id[pipeline["pipeline_id"]] = self.public_pipeline(pipeline)
        return sorted(by_id.values(), key=lambda x: x.get("created_at", 0), reverse=True)[:limit]
