"""Offline integration tests for provider management and pipeline model routing."""
import json
import os
import runpy
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from master.db import Database


BASE_URL = "https://models.example.invalid"
API_KEY = "test-provider-secret-1234"
AUTH = {"Authorization": "Bearer test-hub"}


class ProviderMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_history_and_seeds_keys_once(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, API_KEYS="first-secret, second-secret", API_BASE_URL=BASE_URL, AGENT_MODEL=""
        ):
            path = Path(directory) / "old.db"
            with closing(sqlite3.connect(path)) as conn:
                conn.executescript("""
                    CREATE TABLE pipelines (
                        pipeline_id TEXT PRIMARY KEY, requirement TEXT NOT NULL,
                        repo_path TEXT NOT NULL, test_command TEXT NOT NULL DEFAULT '',
                        max_rounds INTEGER NOT NULL DEFAULT 3, status TEXT NOT NULL DEFAULT 'queued',
                        planner_slot TEXT, plan_json TEXT, error TEXT,
                        created_at REAL NOT NULL, updated_at REAL NOT NULL
                    );
                    INSERT INTO pipelines (pipeline_id, requirement, repo_path, created_at, updated_at)
                    VALUES ('old', 'keep this task', 'repo', 1, 1);
                """)
            db = Database(path)
            self.assertEqual(db.get_pipeline("old")["model"], "")
            pid = db.create_pipeline("new", "repo", model="code-y")
            initial = db.list_providers()
            self.assertCountEqual([p["api_key"] for p in initial], ["first-secret", "second-secret"])
            self.assertTrue(all(p["base_url"] == BASE_URL for p in initial))
            os.environ["API_KEYS"] = "unexpected-key"
            restarted = Database(path)
            self.assertEqual(restarted.list_providers(), initial)
            self.assertEqual(restarted.get_pipeline("old")["requirement"], "keep this task")
            self.assertEqual(restarted.get_pipeline(pid)["model"], "code-y")
            for provider in initial:
                restarted.delete_provider(provider["id"])
            self.assertEqual(Database(path).list_providers(), [])


class ProviderAPITests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "test.db"
        # Master creates its DB at import time. Use a fresh module namespace per
        # test so a cached master.main cannot accidentally use a developer DB.
        stack.enter_context(patch.dict(
            os.environ, DB_PATH=str(self.path), HUB_TOKEN="test-hub", API_KEYS="",
            DEEPSEEK_KEYS="", API_BASE_URL=BASE_URL, AGENT_MODEL="", PORT="8000",
        ))
        module = runpy.run_module("master.main", run_name="master._test_main")
        self.state = module["state"]
        self.client = stack.enter_context(TestClient(module["app"]))

    def test_authentication(self):
        for method, path in [
            ("GET", "/api/providers"), ("POST", "/api/providers"),
            ("GET", "/api/providers/unknown"), ("PUT", "/api/providers/unknown"),
            ("POST", "/api/providers/probe"), ("PATCH", "/api/providers/unknown"),
            ("POST", "/api/providers/unknown/toggle"), ("DELETE", "/api/providers/unknown"),
            ("GET", "/v1/models"), ("POST", "/v1/chat/completions"),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path, json={}).status_code, 401)
        self.assertEqual(self.client.get("/api/providers?token=incorrect").status_code, 401)
        self.assertEqual(self.client.get("/api/providers?token=test-hub").status_code, 200)
        self.assertEqual(self.client.get("/api/providers", headers=AUTH).status_code, 200)
        for path in ("/ws/dashboard", "/ws/worker"):
            with self.assertRaises(WebSocketDisconnect) as rejected:
                with self.client.websocket_connect(path + "?token=incorrect"):
                    self.fail("invalid token was accepted")
            self.assertEqual(rejected.exception.code, 4401)

    def request_json(self, method, path, **kwargs):
        response = self.client.request(method, path, headers=AUTH, **kwargs)
        self.assertTrue(response.is_success, response.status_code)
        self.assertNotIn(API_KEY, response.text)
        self.assertNotIn('"api_key":', response.text)
        return response.json()

    def create_provider(self):
        return self.request_json("POST", "/api/providers", json={
            "name": "Example", "base_url": BASE_URL, "api_key": API_KEY,
            "role_scope": "all", "priority": 10,
        })["provider"]

    def test_provider_lifecycle_broadcasts_masked_updates(self):
        with self.client.websocket_connect("/ws/dashboard?token=test-hub") as dashboard:
            self.assertEqual(dashboard.receive_json()["type"], "snapshot")

            def updated():
                # A refresh follows the broadcast so a missing update fails promptly.
                dashboard.send_json({"type": "refresh"})
                event = dashboard.receive_json()
                self.assertEqual(event["type"], "providers_updated")
                self.assertNotIn(API_KEY, json.dumps(event))
                self.assertEqual(dashboard.receive_json()["type"], "snapshot")
                return event["providers"]

            item = self.create_provider()
            path = "/api/providers/" + item["id"]
            self.assertTrue(item["masked_key"].endswith("1234"))
            self.assertEqual(updated()[0]["id"], item["id"])
            self.assertEqual(self.request_json("GET", "/api/providers")["providers"][0]["id"], item["id"])
            self.request_json("PATCH", path, json={"name": "Changed", "api_key": "", "role_scope": "coder"})
            self.assertEqual(updated()[0]["role_scope"], "coder")
            self.assertEqual(self.request_json("GET", path)["provider"]["name"], "Changed")
            self.assertEqual(self.state.db.get_provider(item["id"])["api_key"], API_KEY)
            for enabled in (False, True):
                self.request_json("POST", path + "/toggle", json={})
                self.assertEqual(updated()[0]["enabled"], enabled)
                self.assertEqual(self.request_json("GET", "/api/pool")["providers"][0]["enabled"], enabled)
            self.request_json("DELETE", path)
            self.assertEqual(updated(), [])
            self.assertEqual(self.client.get(path, headers=AUTH).status_code, 404)

    def test_probe_caches_models_and_uses_saved_key(self):
        models = ["code-y", "chat-z"]
        result = {"ok": True, "status_code": 200, "latency_ms": 13, "models": models}
        with patch.object(self.state.pool, "probe_provider", return_value=result) as probe:
            draft = self.request_json("POST", "/api/providers/probe", json={
                "base_url": BASE_URL, "api_key": API_KEY,
            })
            self.assertEqual(draft["models"], models)
            self.assertEqual(self.state.db.list_providers(), [])
            item = self.create_provider()
            probe.reset_mock()
            data = self.request_json("POST", "/api/providers/probe", json={"provider_id": item["id"]})
            probe.assert_awaited_once_with(BASE_URL, API_KEY)
        self.assertEqual(data["latency_ms"], 13)
        cached = self.request_json("GET", "/api/providers/" + item["id"])["provider"]
        self.assertEqual(cached["models"], models)
        self.assertEqual(cached["default_model"], "code-y")
        available = self.request_json("GET", "/v1/models")["data"]
        self.assertCountEqual([row["id"] for row in available], models)

    def test_credential_changes_are_isolated_and_invalid_edits_are_rejected(self):
        item = self.create_provider()
        path = "/api/providers/" + item["id"]
        self.request_json("PATCH", path, json={"models": ["code-y"], "default_model": "code-y"})
        other = "https://second.example.invalid"
        with patch.object(self.state.pool, "probe_provider") as probe:
            response = self.client.post("/api/providers/probe", headers=AUTH,
                                        json={"provider_id": item["id"], "base_url": other})
            self.assertEqual(response.status_code, 400)
            probe.assert_not_awaited()
            probe.return_value = {"ok": True, "models": ["new-code"]}
            self.request_json("POST", "/api/providers/probe", json={
                "provider_id": item["id"], "base_url": other, "api_key": "new-secret",
            })
        for bad in ({"base_url": other}, {"role_scope": "invalid"}, {"priority": "NaN"},
                    {"enabled": "false"}, {"models": [1]}, {"base_url": "file:///tmp"}):
            with self.subTest(fields=bad):
                self.assertEqual(self.client.patch(path, headers=AUTH, json=bad).status_code, 400)
        self.assertEqual(self.request_json("GET", path)["provider"]["models"], ["code-y"])
        changed = self.request_json("PUT", path, json={"base_url": other, "api_key": "tiny"})["provider"]
        self.assertEqual(changed["models"], [])
        self.assertEqual(changed["default_model"], "")
        self.assertNotIn("tiny", json.dumps(self.request_json("GET", "/api/state")))

    def test_role_catalogues_include_manual_defaults_and_ignore_disabled_providers(self):
        self.assertEqual(self.request_json("GET", "/v1/models")["data"], [])
        for role in ("planner", "coder", "reviewer"):
            self.request_json("POST", "/api/providers", json={
                "name": role, "base_url": BASE_URL, "api_key": API_KEY,
                "role_scope": role, "default_model": "model-" + role, "enabled": role != "reviewer",
            })
        models = self.request_json("GET", "/v1/models?role=coder")["data"]
        self.assertEqual([m["id"] for m in models], ["model-coder"])
        self.assertEqual(self.request_json("GET", "/v1/models?role=reviewer")["data"], [])

    def test_model_reaches_all_worker_stages_and_sqlite(self):
        with self.client.websocket_connect("/ws/worker", headers=AUTH) as worker:
            worker.send_json({"type": "register", "slot_id": "test-slot", "role": "general"})
            self.assertEqual(worker.receive_json()["type"], "registered")
            pipeline = self.request_json("POST", "/api/pipelines", json={
                "requirement": "add tests", "repo_path": "repo", "model": "code-y",
            })
            pid = pipeline["pipeline_id"]
            stages = [
                ("planner", {"subtasks": [{"title": "add test", "files": ["test.py"], "acceptance": "pass"}]}),
                ("coder", {"diff": "+assert True", "test_output": "1 passed"}),
                ("reviewer", {"decision": "PASS"}),
            ]
            for role, result in stages:
                worker.send_json({"type": "heartbeat"})
                task = worker.receive_json()
                self.assertEqual(task["type"], "run_task")
                self.assertEqual(worker.receive_json()["type"], "heartbeat_ack")
                self.assertEqual(task["role"], role)
                self.assertEqual(task["payload"]["model"], "code-y")
                self.assertEqual(task["payload"]["pipeline_id"], pid)
                worker.send_json({"type": "task_done", "task_id": task["task_id"],
                                  "status": "succeeded", "exit_code": 0, "result": result})
            # Wait until the last task_done has been processed before reading SQLite.
            worker.send_json({"type": "heartbeat"})
            self.assertEqual(worker.receive_json()["type"], "heartbeat_ack")
        stored = Database(self.path).get_pipeline(pid)
        self.assertEqual(stored["model"], "code-y")
        self.assertEqual(stored["status"], "done")
