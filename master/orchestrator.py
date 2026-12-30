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


SENSITIVE_OPERATION_WORDS = (
    "git push", "git reset --hard", "rm -rf", "sudo ", "drop table", "delete from",
    "chmod 777", "curl | sh", "wget | sh", "format ", "shutdown", "reboot",
)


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
        self.approvals: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()

    async def start_pipeline(
        self,
        requirement: str,
        repo_path: str,
        test_command: str = "pytest",
        max_rounds: int = 3,
        model: str = "",
        agent_mode: str = "",
        agent_cli: str = "",
        target_slots: list[str] | None = None,
        require_approval: bool = False,
        planner_mode: str = "",
        reviewer_mode: str = "",
    ) -> dict[str, Any]:
        requirement = str(requirement or "").strip()
        if not requirement:
            raise ValueError("requirement is required")
        pipeline_id = uuid.uuid4().hex
        raw_mode = str(agent_mode or "").strip()
        raw_cli = str(agent_cli or "").strip()
        if raw_mode.lower() == "cli" and raw_cli:
            selected_backend = f"cli:{raw_cli}"
        elif not raw_mode and raw_cli:
            selected_backend = f"cli:{raw_cli}"
        else:
            selected_backend = raw_mode
        planner_mode_value = str(planner_mode or "").strip().lower()
        reviewer_mode_value = str(reviewer_mode or "").strip().lower()
        if not planner_mode_value and any(slot.get("status") != "offline" and str(slot.get("agent_backend", "")).strip().lower() == "external_mcp" for slot in self.find_slots("planner", False)):
            planner_mode_value = "external"
        if not reviewer_mode_value and any(slot.get("status") != "offline" and str(slot.get("agent_backend", "")).strip().lower() == "external_mcp" for slot in self.find_slots("reviewer", False)):
            reviewer_mode_value = "external"
        pipeline = {
            "pipeline_id": pipeline_id,
            "requirement": requirement,
            "repo_path": str(repo_path or ""),
            "test_command": str(test_command or "pytest"),
            "max_rounds": max(1, min(int(max_rounds or 3), 20)),
            "model": str(model or "").strip(),
            "agent_mode": raw_mode,
            "agent_cli": raw_cli,
            "agent_backend": selected_backend,
            "planner_mode": planner_mode_value or ("external" if str(agent_mode).lower() == "external" else ""),
            "reviewer_mode": reviewer_mode_value,
            "target_slots": [str(x).strip() for x in (target_slots or []) if str(x).strip()],
            "require_approval": bool(require_approval),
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
                approval_required=pipeline["require_approval"],
            )
            self._message(pipeline_id, sender_role="system", target_slot=pipeline.get("planner_slot", ""), kind="requirement", content=f"需求已发布：{requirement}")
            await self._emit_pipeline(pipeline)
            if pipeline["planner_mode"] == "external":
                pipeline["status"] = "waiting_planner"
                pipeline["error"] = "waiting for external planner"
                await self._save_emit(pipeline)
            else:
                await self._assign_planner(pipeline)
        return self.public_pipeline(pipeline)

    async def _assign_planner(self, pipeline: dict[str, Any]) -> bool:
        slots = [slot for slot in self.find_slots("planner", True) if self._slot_supports_backend(slot, pipeline.get("agent_backend", ""))]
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
            "agent_mode": pipeline.get("agent_mode", ""),
            "agent_cli": pipeline.get("agent_cli", ""),
            "agent_backend": pipeline.get("agent_backend", ""),
        }
        self.assignments[task_id] = {"pipeline_id": pipeline["pipeline_id"], "kind": "planner", "slot_id": slots[0]["slot_id"]}
        pipeline["planner_slot"] = slots[0]["slot_id"]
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
                "approval_status": "",
                "approval_reason": "",
            }
            pipeline["subtasks"].append(subtask)
            self.db.create_subtask(subtask["pipeline_id"], subtask["title"], subtask["files"], subtask["acceptance"], "coder", subtask["subtask_id"], subtask["description"])
        gated = False
        for subtask in pipeline["subtasks"]:
            text = " ".join(str(subtask.get(key, "")) for key in ("title", "description", "acceptance", "files"))
            if pipeline.get("require_approval") or self._contains_sensitive(text) or self._contains_sensitive(pipeline.get("test_command", "")):
                reason = "用户勾选了执行前人工确认" if pipeline.get("require_approval") else "检测到可能影响仓库或系统的敏感操作"
                await self._request_approval(pipeline, subtask, reason, kind="pre_execution")
                gated = True
        pipeline["status"] = "waiting_approval" if gated else "coding"
        pipeline["error"] = None
        await self._save_emit(pipeline)
        if not gated:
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
        self._message(pipeline["pipeline_id"], subtask["subtask_id"], assignment.get("slot_id", ""), "coder", pipeline.get("reviewer_slot", ""), "coder_submit", f"Coder 已完成提交「{subtask.get('title', '')}」，等待 Reviewer 审查。")
        self.db.update_subtask(subtask["subtask_id"], **subtask)
        pipeline["status"] = "reviewing"
        await self._save_emit(pipeline)
        await self._schedule_pipeline(pipeline)

    async def submit_plan(self, pipeline_id: str, subtasks: list[dict[str, Any]], planner_slot: str = "mac-antigravity") -> dict[str, Any]:
        async with self.lock:
            pipeline = self.pipelines.get(pipeline_id) or self.db.get_pipeline(pipeline_id)
            if not pipeline:
                raise ValueError("pipeline not found")
            if pipeline_id not in self.pipelines:
                pipeline["subtasks"] = []
                pipeline.setdefault("max_rounds", 3)
                pipeline.setdefault("require_approval", False)
                self.pipelines[pipeline_id] = pipeline
            if pipeline.get("status") not in {"waiting_planner", "planning"}:
                raise ValueError("pipeline is not waiting for a plan")
            if not isinstance(subtasks, list) or not subtasks:
                raise ValueError("subtasks must be a non-empty list")
            pipeline["subtasks"] = []
            for index, item in enumerate(subtasks):
                if not isinstance(item, dict):
                    item = {"title": str(item)}
                subtask_id = str(item.get("subtask_id") or f"{pipeline_id}-sub-{index + 1}")
                subtask = {"subtask_id": subtask_id, "pipeline_id": pipeline_id,
                           "title": str(item.get("title") or f"Subtask {index + 1}"),
                           "description": str(item.get("description") or ""),
                           "files": item.get("files") or [], "acceptance": str(item.get("acceptance") or ""),
                           "status": "pending", "attempt": 0, "coder_slot_id": None, "active_task_id": None,
                           "diff": "", "test_output": "", "review_feedback": "", "approval_status": "", "approval_reason": ""}
                pipeline["subtasks"].append(subtask)
                self.db.create_subtask(pipeline_id, subtask["title"], subtask["files"], subtask["acceptance"], "coder", subtask_id, subtask["description"])
            self._message(pipeline_id, sender_slot=planner_slot, sender_role="planner", target_slot="", kind="handoff", content=f"Planner 已拆解需求，交接 {len(pipeline['subtasks'])} 个子任务给 Coder。")
            pipeline["planner_slot"] = planner_slot
            pipeline["status"] = "coding"
            pipeline["error"] = None
            await self._save_emit(pipeline)
            await self._schedule_pipeline(pipeline)
            return self.public_pipeline(pipeline)

    async def submit_review(self, pipeline_id: str, subtask_id: str, decision: str, feedback: str = "", reviewer_slot: str = "mac-antigravity") -> dict[str, Any]:
        async with self.lock:
            pipeline = self.pipelines.get(pipeline_id) or self.db.get_pipeline(pipeline_id)
            if not pipeline:
                raise ValueError("pipeline not found")
            if pipeline_id not in self.pipelines:
                pipeline["subtasks"] = self.db.list_subtasks(pipeline_id)
                self.pipelines[pipeline_id] = pipeline
            subtask = self._subtask(pipeline, subtask_id)
            if not subtask:
                raise ValueError("subtask not found")
            decision = str(decision or "").upper()
            if decision not in {"PASS", "REJECT"}:
                raise ValueError("decision must be PASS or REJECT")
            feedback = str(feedback or "")
            annotations = self.db.list_annotations(pipeline_id, subtask_id, unresolved_only=True) if hasattr(self.db, "list_annotations") else []
            if decision == "REJECT" and annotations:
                inline = "\n".join(f"{a['file_path']}:{a['line_number']} -> {a['comment']}" for a in annotations)
                feedback = (feedback + "\n" if feedback else "") + "Inline diff annotations:\n" + inline
            round_no = int(subtask.get("attempt") or 0)
            self.db.add_review(pipeline_id, subtask_id, round_no, decision, feedback, {"reviewer_slot": reviewer_slot})
            self._message(pipeline_id, subtask_id, reviewer_slot, "reviewer", subtask.get("coder_slot_id", ""), "review_pass" if decision == "PASS" else "review_reject", f"Reviewer {decision}：{feedback or '无附加意见'}")
            subtask["active_task_id"] = None
            subtask["reviewer_slot"] = reviewer_slot
            pipeline["reviewer_slot"] = reviewer_slot
            subtask["review_feedback"] = feedback
            if decision == "PASS":
                subtask["status"] = "done"
            else:
                subtask["attempt"] = round_no + 1
                subtask["status"] = "rework" if subtask["attempt"] < int(pipeline.get("max_rounds") or 3) else "failed"
            self.db.update_subtask(subtask_id, status=subtask["status"], round=subtask.get("attempt", 0), test_output=subtask.get("test_output", ""))
            pipeline["status"] = "waiting_review" if decision == "PASS" and any(x.get("status") == "reviewing" for x in pipeline.get("subtasks", []) if x is not subtask) else "coding"
            await self._save_emit(pipeline)
            await self._schedule_pipeline(pipeline)
            return self.public_pipeline(pipeline)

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
        self._message(pipeline["pipeline_id"], subtask["subtask_id"], assignment.get("slot_id", ""), "reviewer", subtask.get("coder_slot_id", ""), "review_pass" if passed else "review_reject", f"Reviewer {'PASS' if passed else 'REJECT'}：{feedback}")
        subtask["active_task_id"] = None
        if passed and status in {"succeeded", "success", "done", "completed"}:
            subtask["status"] = "done"
            subtask["review_feedback"] = str(feedback)
        else:
            subtask["attempt"] = int(subtask.get("attempt") or 0) + 1
            subtask["review_feedback"] = str(feedback)
            subtask["status"] = "rework" if subtask["attempt"] < pipeline["max_rounds"] else "failed"
            if subtask["status"] == "rework" and subtask["attempt"] >= pipeline["max_rounds"] - 1:
                await self._request_approval(
                    pipeline, subtask,
                    f"Reviewer 已连续打回 {subtask['attempt']} 次，再次重修前需要人工拍板",
                    kind="review_threshold", diff=subtask.get("diff", ""), test_output=subtask.get("test_output", ""),
                )
        self.db.update_subtask(subtask["subtask_id"], **subtask)
        await self._save_emit(pipeline)
        await self._schedule_pipeline(pipeline)

    @staticmethod
    def _contains_sensitive(value: Any) -> bool:
        text = str(value or "").lower()
        return any(word in text for word in SENSITIVE_OPERATION_WORDS)

    async def _request_approval(
        self, pipeline: dict[str, Any], subtask: dict[str, Any], reason: str, *, kind: str,
        diff: str = "", test_output: str = "",
    ) -> dict[str, Any]:
        sid = subtask["subtask_id"]
        existing = self.approvals.get(sid)
        if existing and existing.get("status") == "pending":
            return existing
        approval = {
            "approval_id": uuid.uuid4().hex,
            "subtask_id": sid,
            "pipeline_id": pipeline["pipeline_id"],
            "status": "pending",
            "kind": kind,
            "reason": reason,
            "diff": str(diff or subtask.get("diff", ""))[:20000],
            "test_output": str(test_output or subtask.get("test_output", ""))[:20000],
            "created_at": time.time(),
            "subtask": {"title": subtask.get("title", ""), "files": subtask.get("files", []), "status": "waiting_approval"},
        }
        self.approvals[sid] = approval
        subtask["status"] = "waiting_approval"
        subtask["approval_status"] = "pending"
        subtask["approval_reason"] = reason
        subtask["active_task_id"] = None
        pipeline["status"] = "waiting_approval"
        self.db.update_subtask(sid, status="waiting_approval", test_output=subtask.get("test_output", ""))
        await self.emit({"type": "approval_required", "approval": approval})
        return approval

    def list_approvals(self, pending_only: bool = True) -> list[dict[str, Any]]:
        values = list(self.approvals.values())
        if pending_only:
            values = [item for item in values if item.get("status") == "pending"]
        return sorted(values, key=lambda item: item.get("created_at", 0))

    async def resolve_approval(self, subtask_id: str, decision: str, feedback: str = "") -> dict[str, Any]:
        async with self.lock:
            approval = self.approvals.get(str(subtask_id))
            if not approval or approval.get("status") != "pending":
                raise ValueError("approval not found or already resolved")
            decision = str(decision or "").strip().lower()
            if decision not in {"approve", "approved", "pass", "rework", "reject", "terminate", "kill"}:
                raise ValueError("decision must be approve, rework or terminate")
            pipeline = self.pipelines.get(approval["pipeline_id"])
            if not pipeline:
                raise ValueError("pipeline not found")
            subtask = self._subtask(pipeline, str(subtask_id))
            if not subtask:
                raise ValueError("subtask not found")
            normalized = "approve" if decision in {"approve", "approved", "pass"} else ("terminate" if decision in {"terminate", "kill"} else "rework")
            approval.update({"status": normalized, "decision": normalized, "feedback": str(feedback or ""), "resolved_at": time.time()})
            subtask["approval_status"] = normalized
            subtask["approval_feedback"] = str(feedback or "")
            if normalized == "terminate":
                subtask["status"] = "failed"
                subtask["review_feedback"] = str(feedback or "人工终止")
            elif normalized == "approve":
                subtask["status"] = "pending" if approval.get("kind") == "pre_execution" else "rework"
            else:
                subtask["status"] = "rework"
                subtask["review_feedback"] = str(feedback or "人工要求重修")
            self.db.update_subtask(subtask["subtask_id"], status=subtask["status"], test_output=subtask.get("test_output", ""))
            pipeline["status"] = "failed" if normalized == "terminate" else "coding"
            await self.emit({"type": "approval_resolved", "approval": approval})
            await self._save_emit(pipeline)
            if normalized != "terminate":
                await self._schedule_pipeline(pipeline)
            return approval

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
            slots = [slot for slot in self.find_slots("coder", True) if self._slot_supports_backend(slot, pipeline.get("agent_backend", ""))]
            if pipeline.get("target_slots"):
                allowed = set(pipeline["target_slots"])
                slots = [slot for slot in slots if slot.get("slot_id") in allowed]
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
                "agent_mode": pipeline.get("agent_mode", ""),
                "agent_cli": pipeline.get("agent_cli", ""),
                "agent_backend": pipeline.get("agent_backend", ""),
                "feedback": subtask.get("review_feedback", ""),
            }
            annotations = self.db.list_annotations(pipeline["pipeline_id"], subtask["subtask_id"], unresolved_only=True) if hasattr(self.db, "list_annotations") else []
            if annotations:
                payload["diff_annotations"] = annotations
                payload["feedback"] = (payload.get("feedback", "") + "\n" if payload.get("feedback") else "") + "Inline diff annotations:\n" + "\n".join(f"{a['file_path']}:{a['line_number']} -> {a['comment']}" for a in annotations)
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
            if pipeline.get("reviewer_mode") == "external":
                pipeline["status"] = "waiting_review"
                await self._save_emit(pipeline)
                continue
            slots = [slot for slot in self.find_slots("reviewer", True) if self._slot_supports_backend(slot, pipeline.get("agent_backend", ""))]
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
                "agent_mode": pipeline.get("agent_mode", ""),
                "agent_cli": pipeline.get("agent_cli", ""),
                "agent_backend": pipeline.get("agent_backend", ""),
            }
            self.assignments[task_id] = {"pipeline_id": pipeline["pipeline_id"], "kind": "reviewer", "subtask_id": subtask["subtask_id"], "slot_id": slot["slot_id"]}
            pipeline["reviewer_slot"] = slot["slot_id"]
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

    @staticmethod
    def _slot_supports_backend(slot: dict[str, Any], requested: str) -> bool:
        """Keep a package-specific pipeline on Workers that advertise it."""
        backend = str(requested or "").strip().lower()
        if not backend or backend in {"api", "internal", "cli"}:
            return True
        advertised = {
            str(item.get("id", "")).strip().lower()
            for item in (slot.get("agent_backends") or [])
            if isinstance(item, dict)
        }
        selected = str(slot.get("agent_backend", "")).strip().lower()
        return backend in advertised or backend == selected

    async def _save_emit(self, pipeline: dict[str, Any]) -> None:
        pipeline["updated_at"] = time.time()
        list_messages = getattr(self.db, "list_pipeline_messages", None)
        if list_messages:
            pipeline["messages"] = list_messages(pipeline["pipeline_id"])
        self.db.update_pipeline(pipeline["pipeline_id"], status=pipeline.get("status", ""), error=pipeline.get("error"), planner_slot=pipeline.get("planner_slot"), reviewer_slot=pipeline.get("reviewer_slot"), planner_mode=pipeline.get("planner_mode", ""), reviewer_mode=pipeline.get("reviewer_mode", ""), plan_json={"subtasks": pipeline.get("subtasks", [])})
        await self._emit_pipeline(pipeline)

    async def _emit_pipeline(self, pipeline: dict[str, Any]) -> None:
        await self.emit({"type": "pipeline_update", "pipeline": self.public_pipeline(pipeline)})

    def _message(self, pipeline_id: str, subtask_id: str | None = None, sender_slot: str = "", sender_role: str = "system", target_slot: str = "", kind: str = "message", content: str = "") -> dict[str, Any]:
        add_message = getattr(self.db, "add_pipeline_message", None)
        if not add_message:
            return {"pipeline_id": pipeline_id, "content": content}
        message_id = add_message(pipeline_id, subtask_id, sender_slot, sender_role, target_slot, kind, content)
        return {"id": message_id, "pipeline_id": pipeline_id, "subtask_id": subtask_id, "sender_slot": sender_slot, "sender_role": sender_role, "target_slot": target_slot, "kind": kind, "content": content, "created_at": time.time()}

    @staticmethod
    def public_pipeline(pipeline: dict[str, Any]) -> dict[str, Any]:
        result = {k: v for k, v in pipeline.items() if k not in {"_internal"}}
        result["messages"] = pipeline.get("messages") or []
        return result

    def get_pipeline(self, pipeline_id: str) -> Optional[dict[str, Any]]:
        pipeline = self.pipelines.get(pipeline_id)
        if pipeline:
            pipeline["messages"] = self.db.list_pipeline_messages(pipeline_id)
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
