"""Exercise actual httpx request and stream handling without contacting providers."""
import asyncio
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from master.db import Database
from master.pool import KeyPool, PoolCoolingError, PoolError, UpstreamError
from worker.agent_runner import AgentRunner


@contextmanager
def mock_network(handler):
    client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    with patch.object(httpx, "AsyncClient", lambda **params: client(transport=transport, **params)):
        yield


def provider(name, priority=100, role="all"):
    return dict(id=name, name=name, base_url=f"https://{name}.example/v1/",
                api_key=f"test-key-{name}", default_model=f"code-{name}",
                models=[f"code-{name}", "chat-common"], role_scope=role, priority=priority)


class SlowBody(httpx.AsyncByteStream):
    async def __aiter__(self):
        raise httpx.ReadTimeout("fixture")
        yield  # pragma: no cover


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_rotation_while_status_is_refreshing(self):
        pool = KeyPool(providers=[provider("a"), provider("b"), provider("c", 110)])
        first, second, third = await asyncio.gather(*(pool.acquire() for _ in range(3)))
        self.assertEqual([p.id for p in (first, second, third)], ["a", "b", "a"])
        pool.status()
        await pool.mark_failure(first, 429)
        await pool.mark_success(third)
        self.assertTrue(pool.status()[0]["cooldown_remaining"] > 59)
        self.assertEqual((await pool.acquire()).id, "b")
        await pool.mark_failure(second, 503)
        self.assertEqual((await pool.acquire()).id, "c")
        with self.assertRaises(PoolCoolingError):
            await pool.acquire("code-a")
        with patch("master.pool.time.time", return_value=first.cooldown_until + 1):
            self.assertEqual((await pool.acquire("code-a")).id, "a")

    async def test_failover_on_status_or_timeout_keeps_private_fields_local(self):
        for fault in (429, 503, "connect", "read"):
            with self.subTest(fault=fault):
                pool = KeyPool(providers=[provider("a", 0), provider("b", 1)])
                attempts = []

                def handler(request):
                    name = request.url.host.split(".")[0]
                    self.assertEqual(request.url.path, "/v1/chat/completions")
                    self.assertEqual(request.headers["Authorization"], f"Bearer test-key-{name}")
                    data = json.loads(request.content)
                    self.assertNotIn("role", data)
                    attempts.append(data["model"])
                    if name == "b":
                        return httpx.Response(200, json={"ok": True})
                    if fault == "connect":
                        raise httpx.ConnectTimeout("fixture")
                    if fault == "read":
                        return httpx.Response(200, stream=SlowBody())
                    return httpx.Response(fault, text="test-key-a")

                with mock_network(handler):
                    self.assertTrue((await pool.chat({"role": "coder", "messages": []}))["ok"])
                self.assertEqual(attempts, ["code-a", "code-b"])
                self.assertTrue(pool.status()[0]["cooldown_remaining"] > 59)
                self.assertNotIn("test-key-a", json.dumps(pool.status()))

    async def test_explicit_model_and_scope_constraints(self):
        pool = KeyPool(providers=[provider("a", 0, "planner"), provider("b", 5, "coder"),
                                  provider("c", 10)])
        self.assertEqual((await pool.acquire("chat-common", "reviewer")).id, "c")
        self.assertEqual((await pool.acquire("chat-common", "coder")).id, "b")
        self.assertEqual((await pool.acquire("code-c", "planner")).id, "c")
        with self.assertRaises(PoolError):
            await pool.acquire("code-a", "coder")
        with mock_network(lambda _: httpx.Response(401, text="test-key-b")):
            with self.assertRaises(UpstreamError) as failed:
                await pool.chat({"role": "coder", "model": "chat-common"})
        self.assertEqual(failed.exception.status_code, 401)
        self.assertNotIn(b"test-key-b", failed.exception.body)
        self.assertFalse(any(p.cooling for p in pool.providers))

    async def test_sse_retries_before_first_chunk_and_never_buffers_tail(self):
        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: hello\n\n"
                self.tail_requested = True
                yield b"data: [DONE]\n\n"

        events = Events()
        events.tail_requested = False

        def handler(request):
            self.assertEqual(json.loads(request.content)["model"], "chat-common")
            return httpx.Response(200, stream=SlowBody() if request.url.host == "a.example" else events)

        pool = KeyPool(providers=[provider("a", 0), provider("b", 1)])
        with mock_network(handler):
            stream = pool.stream_chat({"model": "chat-common", "stream": True})
            self.assertEqual(await anext(stream), b"data: hello\n\n")
            self.assertFalse(events.tail_requested)
            self.assertEqual([s async for s in stream], [b"data: [DONE]\n\n"])
        self.assertEqual(pool.status()[0]["last_status"], 504)

    async def test_discover_missing_models_per_role_and_reload_on_edit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, API_KEYS="", DEEPSEEK_KEYS=""):
            db = Database(Path(tmp) / "test.db")
            db.create_provider(provider("a", 1, "planner"))
            db.create_provider({**provider("b", 2, "coder"), "default_model": "", "models": []})
            db.create_provider(provider("c", 10))
            pool = KeyPool(db=db)
            calls = []

            def handler(request):
                calls.append(str(request.url))
                return httpx.Response(200, json={"data": [{"id": m} for m in (
                    "qwen-embedding", "new-coder", "new-coder", "other", "audio-gpt"
                )]})

            with mock_network(handler):
                self.assertEqual((await pool.available_models("planner"))[0], "code-a")
                self.assertFalse(calls)
                first, second = await asyncio.gather(*(pool.available_models("coder") for _ in range(2)))
                self.assertEqual(first, second)
                self.assertEqual(first[0], "new-coder")
                self.assertNotIn("code-a", first)
                self.assertEqual(calls, ["https://b.example/v1/models"])
                self.assertEqual(db.get_provider("b")["models"], ["new-coder", "other", "audio-gpt", "qwen-embedding"])
                db.set_provider_enabled("b", False)
                self.assertEqual((await pool.available_models("coder"))[0], "code-c")
                db.delete_provider("c")
                self.assertEqual(await pool.available_models("coder"), [])

    async def test_worker_auto_discovery_and_manual_override(self):
        calls = []

        def handler(request):
            self.assertEqual(request.headers["Authorization"], "Bearer hub")
            if request.method == "GET":
                self.assertEqual(request.url.path, "/v1/models")
                role = request.url.params["role"]
                calls.append(role)
                return httpx.Response(200, json={"data": [{"id": "gpt-embedding"}, {"id": f"chat-{role}"}]})
            body = json.loads(request.content)
            calls.append((body["role"], body["model"], request.headers.get("X-Agent-Auto-Model")))
            return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

        with tempfile.TemporaryDirectory() as tmp, mock_network(handler), patch.dict(os.environ, AGENT_MODEL=""):
            runner = AgentRunner(token="hub", workspace_root=tmp)
            await runner._chat([], role="planner")
            await runner._chat([], role="coder")
            runner.model = "configured"
            await runner._chat([], role="reviewer")
            await runner._chat([], role="reviewer", model="explicit")
        self.assertEqual(calls, ["planner", ("planner", "chat-planner", "1"),
                                 "coder", ("coder", "chat-coder", "1"),
                                 ("reviewer", "configured", None), ("reviewer", "explicit", None)])
