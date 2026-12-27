"""Dynamic multi-provider OpenAI-compatible API pool.

Providers are persisted by :mod:`master.db` and reloaded before every request,
so editing a provider in the web panel takes effect without restarting Master.
A legacy ``API_KEYS``/``API_BASE_URL`` constructor remains supported.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Mapping

import httpx


class PoolError(RuntimeError):
    pass


class PoolCoolingError(PoolError):
    def __init__(self, retry_after: float):
        self.retry_after = max(0.0, float(retry_after))
        super().__init__("all matching API providers are cooling down")


class UpstreamError(PoolError):
    def __init__(self, status_code: int, body: bytes = b"", headers: Mapping[str, str] | None = None, provider_id: str | None = None):
        self.status_code = int(status_code)
        self.body = body
        self.headers = dict(headers or {})
        self.provider_id = provider_id
        super().__init__(f"upstream returned HTTP {self.status_code}")


@dataclass
class KeyState:
    """Compatibility state for callers that used the original single-key pool."""

    key: str = field(repr=False)
    calls: int = 0
    failures: int = 0
    cooldown_until: float = 0.0
    last_status: int | None = None


@dataclass
class ProviderState:
    id: str
    name: str
    base_url: str
    api_key: str = field(repr=False)
    default_model: str = ""
    models: list[str] | None = None
    role_scope: str = "all"
    priority: int = 100
    enabled: bool = True
    calls: int = 0
    failures: int = 0
    cooldown_until: float = 0.0
    last_status: int | None = None
    last_error: str | None = None
    last_used: int = -1

    @property
    def cooling(self) -> bool:
        return self.cooldown_until > time.time()

    @property
    def key(self) -> str:
        """Backward-compatible alias for the provider API key."""
        return self.api_key


@dataclass
class StreamHandle:
    client: httpx.AsyncClient
    response: httpx.Response
    provider: ProviderState
    first: bytes = b""
    chunks: AsyncIterator[bytes] | None = None

    @property
    def state(self) -> ProviderState:
        """Backward-compatible alias used by the former single-key pool."""
        return self.provider


class KeyPool:
    def __init__(
        self,
        keys: str | list[str] | None = None,
        base_url: str | None = None,
        cooldown_seconds: float = 60.0,
        *,
        providers: list[Mapping[str, Any]] | None = None,
        db: Any | None = None,
        provider_loader: Callable[[], Any] | None = None,
    ):
        # Also permit KeyPool(db=database) and KeyPool(database) for integrations.
        if db is None and keys is not None and hasattr(keys, "list_providers"):
            db, keys = keys, None
        self.db = db
        self.provider_loader = provider_loader or (db.list_providers if db is not None and hasattr(db, "list_providers") else None)
        self.base_url = self._normalise_base(base_url or os.getenv("API_BASE_URL", "https://api.deepseek.com"))
        self.cooldown_seconds = float(cooldown_seconds)
        self._states: dict[str, ProviderState] = {}
        self._cursor = -1
        self._lock = asyncio.Lock()
        self._discovery_lock = asyncio.Lock()
        self.lock = self._lock
        self._static_providers: list[Mapping[str, Any]] | None = providers
        self._legacy_keys = self._parse_keys(keys)
        self.refresh()

    @staticmethod
    def _parse_keys(keys: str | list[str] | None) -> list[str]:
        if keys is None:
            keys = os.getenv("API_KEYS") or os.getenv("DEEPSEEK_KEYS") or ""
        if isinstance(keys, str):
            return [x.strip() for x in keys.split(",") if x.strip()]
        return [str(x).strip() for x in (keys or []) if str(x).strip()]

    @staticmethod
    def _normalise_base(url: str) -> str:
        value = str(url or "").strip().rstrip("/")
        if not value:
            return value
        parts = urlsplit(value)
        if parts.scheme and parts.netloc:
            path = re.sub(r"/{2,}", "/", parts.path or "")
            return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", ""))
        return value

    @classmethod
    def _provider_from_mapping(cls, item: Mapping[str, Any], fallback_index: int = 0) -> ProviderState:
        provider_id = str(item.get("id") or item.get("provider_id") or f"provider-{fallback_index}")
        models = item.get("models", item.get("models_json", []))
        if isinstance(models, str):
            try:
                models = json.loads(models)
            except Exception:
                models = [models] if models else []
        if not isinstance(models, list):
            models = list(models or [])
        return ProviderState(
            id=provider_id,
            name=str(item.get("name") or provider_id),
            base_url=cls._normalise_base(str(item.get("base_url") or "")),
            api_key=str(item.get("api_key") or ""),
            default_model=str(item.get("default_model") or ""),
            models=[str(x) for x in models if str(x)],
            role_scope=str(item.get("role_scope") or "all").lower(),
            priority=int(item.get("priority", 100)),
            enabled=bool(item.get("enabled", True)),
        )

    def refresh(self, providers: list[Mapping[str, Any]] | None = None) -> list[ProviderState]:
        if providers is None:
            if self.provider_loader is not None:
                providers = list(self.provider_loader() or [])
            elif self._static_providers is not None:
                providers = self._static_providers
            elif self._legacy_keys:
                providers = [
                    {"id": f"legacy-{index}", "name": f"API Key {index}", "base_url": self.base_url,
                     "api_key": key, "default_model": os.getenv("AGENT_MODEL", ""),
                     "models": [], "role_scope": "all", "priority": 100, "enabled": True}
                    for index, key in enumerate(self._legacy_keys, 1)
                ]
            else:
                providers = []
        previous = self._states
        current: dict[str, ProviderState] = {}
        for index, item in enumerate(providers, 1):
            state = self._provider_from_mapping(item, index)
            old = previous.get(state.id)
            if old and (state.base_url, state.api_key) == (old.base_url, old.api_key):
                # Keep the exact object held by in-flight requests. A credential
                # replacement instead gets its own counters and circuit breaker.
                old.name, old.enabled = state.name, state.enabled
                old.priority, old.role_scope = state.priority, state.role_scope
                old.default_model, old.models = state.default_model, state.models
                state = old
            current[state.id] = state
        self._states = current
        return list(current.values())

    # Friendly aliases for main.py and small integrations.
    reload = refresh
    load_providers = refresh

    @property
    def providers(self) -> list[ProviderState]:
        self.refresh()
        return list(self._states.values())

    @property
    def states(self) -> list[ProviderState]:
        """Expose provider states under the legacy ``states`` name."""
        return self.providers

    @property
    def cursor(self) -> int:
        return self._cursor

    @cursor.setter
    def cursor(self, value: int) -> None:
        self._cursor = int(value)

    @staticmethod
    def _mask(key: str) -> str:
        suffix = key[-4:] if len(key) > 6 else "****"
        return f"***{suffix}"

    def status(self) -> list[dict[str, Any]]:
        self.refresh()
        now = time.time()
        result = []
        for provider in sorted(self._states.values(), key=lambda x: (x.priority, x.name.lower())):
            remaining = max(0.0, provider.cooldown_until - now)
            result.append({
                "id": provider.id,
                "provider_id": provider.id,
                "name": provider.name,
                "base_url": provider.base_url,
                "masked_key": self._mask(provider.api_key),
                "suffix": self._mask(provider.api_key)[-4:],
                "default_model": provider.default_model,
                "model": provider.default_model,
                "models": list(provider.models or []),
                "chat_models": [mid for mid in dict.fromkeys([provider.default_model, *(provider.models or [])])
                                if mid and self._model_sort_key(mid)[0] < 2],
                "role_scope": provider.role_scope,
                "priority": provider.priority,
                "enabled": provider.enabled,
                "available": provider.enabled and remaining <= 0,
                "status": "disabled" if not provider.enabled else ("cooling" if remaining > 0 else "available"),
                "cooldown_remaining": round(remaining, 1),
                "calls": provider.calls,
                "total_calls": provider.calls,
                "failures": provider.failures,
                "last_status": provider.last_status,
                "last_error": provider.last_error,
            })
        return result

    snapshot = status
    get_status = status

    @staticmethod
    def _role_matches(provider: ProviderState, role: str | None) -> bool:
        if not role or provider.role_scope in {"", "all", "*"}:
            return True
        return provider.role_scope == str(role).lower()

    @staticmethod
    def _model_sort_key(model_id: str) -> tuple[int, str]:
        name = model_id.lower()
        utility = ("embed", "rerank", "audio", "tts", "whisper", "moderation",
                   "image", "dall-e", "transcri", "realtime", "speech", "video")
        chat = ("chat", "code", "coding", "instruct", "reasoner", "sonnet",
                "opus", "gpt", "claude", "qwen", "deepseek", "gemini")
        if any(word in name for word in utility):
            return 2, name
        return (0 if any(word in name for word in chat) else 1), name

    @classmethod
    def recommended(cls, models: list[str], default: str = "") -> str:
        if default and cls._model_sort_key(default)[0] < 2:
            return default
        # Preserve the probe's order among equally suitable models.
        best = min(models, key=lambda mid: cls._model_sort_key(mid)[0], default="")
        return best if cls._model_sort_key(best)[0] < 2 else ""

    @staticmethod
    def _rank(provider: ProviderState, role: str | None) -> tuple[int, bool]:
        return provider.priority, bool(role and provider.role_scope != role)

    async def acquire(
        self, model: str | None = None, role: str | None = None, *,
        exclude: set[str] | None = None, auto: bool = False,
    ) -> ProviderState:
        async with self._lock:
            matching = []
            for item in self.refresh():
                if (not item.enabled or not self._role_matches(item, role)
                        or (exclude and item.id in exclude)):
                    continue
                known = item.models or []
                if auto and not self.recommended(known, item.default_model):
                    continue
                if model and (known or item.default_model) and model not in known and model != item.default_model:
                    continue
                matching.append(item)
            if not matching:
                raise PoolError("no enabled provider matches the requested role and model")
            now = time.time()
            available = [item for item in matching if item.cooldown_until <= now]
            if not available:
                raise PoolCoolingError(min(item.cooldown_until for item in matching) - now)
            # Prefer known support over an unprobed key. Last-use order rotates
            # peers even when requests for different roles are interleaved.
            selected = min(available, key=lambda p: (
                bool(model and not (p.models or p.default_model)),
                self._rank(p, role), p.last_used,
            ))
            self._cursor += 1
            selected.last_used = self._cursor
            selected.calls += 1
            return selected

    async def mark_failure(self, provider: ProviderState, status: int) -> None:
        async with self._lock:
            provider.last_status = status
            provider.last_error = f"HTTP {status}"
            if status == 429 or status >= 500:
                provider.failures += 1
                provider.cooldown_until = time.time() + self.cooldown_seconds

    async def mark_success(self, provider: ProviderState) -> None:
        async with self._lock:
            if provider.cooling:  # A concurrent request already opened the circuit.
                return
            provider.last_status = 200
            provider.last_error = None
            provider.failures = 0
            provider.cooldown_until = 0.0

    @classmethod
    def _endpoint(cls, base_url: str, path: str) -> str:
        base = cls._normalise_base(base_url)
        request_path = "/" + path.lstrip("/")
        parts = urlsplit(base)
        base_path = parts.path.rstrip("/")
        # OpenAI-compatible roots normally need /v1. Google Gemini's
        # /v1beta/openai root already contains the version and compatibility
        # namespace, so adding another /v1 is invalid.
        versioned = bool(re.search(r"/v\d+(?:beta|alpha)?(?:/openai)?$", base_path, re.I))
        if not versioned:
            base_path += "/v1"
        if request_path.startswith("/v1/"):
            request_path = request_path[3:]
        return urlunsplit((parts.scheme, parts.netloc, base_path + request_path, "", "")) if parts.scheme and parts.netloc else base + ("" if request_path.startswith(base_path) else request_path)

    async def open_request(
        self,
        payload: Mapping[str, Any] | None = None,
        method: str = "POST",
        path: str = "/v1/chat/completions",
        headers: Mapping[str, str] | None = None,
        *,
        model: str | None = None,
        role: str | None = None,
        buffered: bool = False,
    ) -> StreamHandle:
        body = dict(payload) if payload is not None else None
        # Workbench routing metadata isn't part of OpenAI's chat schema.
        if body is not None:
            routing_role = body.pop("role", None)
            role = role or routing_role
            model = model or body.get("model")
        auto = body is not None and not model and self.db is not None
        if auto:
            await self.available_models(role)

        attempted: set[str] = set()
        last_error = None
        while True:
            try:
                provider = await self.acquire(model, role, exclude=attempted, auto=auto)
            except PoolError:
                if last_error is not None:
                    raise last_error
                raise
            attempted.add(provider.id)
            if body is not None:
                # Resolve again on failover. Pinned models never change.
                selected = model or self.recommended(provider.models or [], provider.default_model)
                if selected:
                    body["model"] = selected
                else:
                    body.pop("model", None)
            request_headers = {"Accept": "text/event-stream", **(headers or {})}
            request_headers["Authorization"] = f"Bearer {provider.api_key}"
            client = httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=15.0))
            response = None
            try:
                request = client.build_request(
                    method, self._endpoint(provider.base_url, path), json=body, headers=request_headers,
                )
                response = await client.send(request, stream=True)
                status = response.status_code
                if response.is_success:
                    if buffered:
                        await response.aread()
                        return StreamHandle(client, response, provider)
                    # Retry a read timeout before any bytes have gone downstream.
                    chunks = response.aiter_bytes()
                    first = await anext(chunks, b"")
                    if not first:
                        raise httpx.RemoteProtocolError("empty upstream stream")
                    return StreamHandle(client, response, provider, first, chunks)
                # Never publish arbitrary upstream error bodies (may echo keys).
                if status < 400:
                    status = 502
            except httpx.TimeoutException:
                status = 504
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
                status = 502
            except BaseException:
                await client.aclose()
                raise

            if response is not None:
                await response.aclose()
            await client.aclose()
            await self.mark_failure(provider, status)
            error = {"error": {"message": f"Upstream HTTP {status}", "type": "upstream_error"}}
            last_error = UpstreamError(status, json.dumps(error).encode(), provider_id=provider.id)
            if status != 429 and status < 500:
                raise last_error

    async def open_stream(
        self, payload: Mapping[str, Any], path: str = "/v1/chat/completions", *,
        model: str | None = None, role: str | None = None,
    ) -> StreamHandle:
        return await self.open_request(payload, method="POST", path=path, model=model, role=role)

    async def iter_stream(self, handle: StreamHandle) -> AsyncIterator[bytes]:
        try:
            if handle.first:
                yield handle.first
            async for chunk in handle.chunks or handle.response.aiter_bytes():
                yield chunk
            await self.mark_success(handle.provider)
        except httpx.HTTPError as exc:
            # Replaying an already-started stream would duplicate output.
            await self.mark_failure(handle.provider, 504 if isinstance(exc, httpx.TimeoutException) else 502)
            raise
        finally:
            await handle.response.aclose()
            await handle.client.aclose()

    async def stream_chat(self, payload: Mapping[str, Any], *, role: str | None = None) -> AsyncIterator[bytes]:
        handle = await self.open_stream(payload, role=role)
        async for chunk in self.iter_stream(handle):
            yield chunk

    proxy_stream = stream_chat

    async def request_bytes(
        self, payload: Mapping[str, Any] | None = None, method: str = "GET",
        path: str = "/v1/models", headers: Mapping[str, str] | None = None, *,
        model: str | None = None, role: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        request_headers = {"Accept": "application/json", **(headers or {})}
        handle = await self.open_request(payload, method, path, request_headers, model=model, role=role, buffered=True)
        try:
            await self.mark_success(handle.provider)
            return handle.response.status_code, dict(handle.response.headers), handle.response.content
        finally:
            await handle.response.aclose()
            await handle.client.aclose()

    async def chat(self, payload: Mapping[str, Any], *, role: str | None = None) -> dict[str, Any]:
        _, _, body = await self.request_bytes(payload, "POST", "/v1/chat/completions", role=role)
        return json.loads(body)

    @classmethod
    async def probe_provider(cls, base_url: str, api_key: str, timeout: float = 15.0) -> dict[str, Any]:
        started = time.perf_counter()
        url = cls._endpoint(base_url, "/v1/models")
        models: list[str] = []
        error = ""
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0))) as client:
                response = await client.get(url, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
            status = response.status_code
            if response.is_success:
                data = response.json()
                rows = data.get("data") if isinstance(data, dict) else data
                if isinstance(rows, list):
                    ids = [r.get("id") if isinstance(r, dict) else r for r in rows]
                    models = sorted({v.strip() for v in ids if isinstance(v, str) and v.strip()
                                     and v != api_key and (len(api_key) < 7 or api_key not in v)},
                                    key=cls._model_sort_key)
                if not models:
                    error = "未返回可用的模型 ID"
            else:
                error = f"模型接口返回 HTTP {status}"
        except httpx.TimeoutException:
            status, error = 504, "模型接口请求超时"
        except (httpx.HTTPError, httpx.InvalidURL):
            status, error = 502, "无法连接模型接口"
        except ValueError:
            status, error = 502, "模型接口未返回有效 JSON"
        result = {"ok": not error, "available": not error, "status_code": status,
                  "recommended_model": cls.recommended(models),
                  "latency_ms": round((time.perf_counter() - started) * 1000, 1), "models": models}
        if error:
            result["error"] = error
        return result

    async def probe_saved(self, stored: Mapping[str, Any]) -> dict[str, Any]:
        """Update the cache only if the tested configuration still exists."""
        result = await self.probe_provider(stored["base_url"], stored["api_key"])
        current = self.db.get_provider(stored["id"])
        if not current or current["updated_at"] != stored["updated_at"]:
            return result
        if result["ok"]:
            models = result["models"]
            default = current["default_model"]
            if default not in models or self._model_sort_key(default)[0] == 2:
                default = self.recommended(models)
            self.db.update_provider(stored["id"], models=models, default_model=default)
        else:
            self.refresh()
            provider = self._states.get(stored["id"])
            if provider:
                await self.mark_failure(provider, result["status_code"])
        return result

    async def available_models(self, role: str | None = None) -> list[str]:
        """Resolve only missing catalogues, including when other keys are cached."""
        if self.db is not None:
            async with self._discovery_lock:
                missing = [p.id for p in self.refresh() if p.enabled and not p.cooling
                           and self._role_matches(p, role) and not p.models and not p.default_model]
                if missing:
                    await asyncio.gather(*(self.probe_saved(self.db.get_provider(pid)) for pid in missing))

        eligible = [p for p in self.refresh() if p.enabled and not p.cooling and self._role_matches(p, role)]
        ids: dict[str, None] = {}
        for provider in sorted(eligible, key=lambda p: self._rank(p, role)):
            if provider.default_model:
                ids[provider.default_model] = None
            ids.update(dict.fromkeys(sorted(provider.models or [], key=self._model_sort_key)))
        # Keep defaults and provider order stable while moving utilities last.
        return sorted(ids, key=lambda mid: self._model_sort_key(mid)[0] == 2)

    async def close(self) -> None:
        return None
