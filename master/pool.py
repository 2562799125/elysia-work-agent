"""Concurrent API key rotation and OpenAI-compatible streaming proxy."""
from __future__ import annotations
import asyncio, json, os, time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping
import httpx

class PoolError(RuntimeError): pass
class PoolCoolingError(PoolError):
    def __init__(self,retry_after): self.retry_after=max(0.0,float(retry_after)); super().__init__('all API keys are cooling down')
class UpstreamError(PoolError):
    def __init__(self,status_code,body=b'',headers=None): self.status_code=int(status_code); self.body=body; self.headers=dict(headers or {}); super().__init__(f'upstream returned HTTP {status_code}')
@dataclass
class KeyState: key:str; calls:int=0; failures:int=0; cooldown_until:float=0.0; last_status:int|None=None
@dataclass
class StreamHandle: client:httpx.AsyncClient; response:httpx.Response; state:KeyState

class KeyPool:
    def __init__(self,keys:str|list[str]|None=None,base_url:str|None=None,cooldown_seconds:float=60.0):
        if keys is None: keys=os.getenv('API_KEYS','')
        if isinstance(keys,str): keys=[x.strip() for x in keys.split(',') if x.strip()]
        self.states=[KeyState(x) for x in (keys or [])]; self.base_url=(base_url or os.getenv('API_BASE_URL','https://api.deepseek.com')).rstrip('/'); self.cooldown_seconds=float(cooldown_seconds); self.cursor=-1; self.lock=asyncio.Lock()
    def status(self):
        now=time.time(); out=[]
        for s in self.states:
            suffix=s.key[-4:] if len(s.key)>6 else '****'; available=s.cooldown_until<=now; out.append({'suffix':suffix,'masked_key':'***'+suffix,'available':available,'status':'available' if available else 'cooling','cooldown_remaining':round(max(0,s.cooldown_until-now),1),'calls':s.calls,'total_calls':s.calls,'failures':s.failures,'last_status':s.last_status})
        return out
    snapshot=status
    get_status=status
    async def acquire(self):
        async with self.lock:
            if not self.states: raise PoolError('API_KEYS is empty')
            now=time.time(); n=len(self.states)
            for i in range(1,n+1):
                idx=(self.cursor+i)%n; s=self.states[idx]
                if s.cooldown_until<=now: self.cursor=idx; s.calls+=1; return s
            raise PoolCoolingError(min(s.cooldown_until for s in self.states)-now)
    async def mark_failure(self,s,status):
        async with self.lock:
            s.last_status=int(status)
            if status==429 or status>=500: s.failures+=1; s.cooldown_until=time.time()+self.cooldown_seconds
    async def mark_success(self,s):
        async with self.lock: s.last_status=200; s.failures=0; s.cooldown_until=0
    def _url(self,path): return path if path.startswith('http') else self.base_url+(path if path.startswith('/') else '/'+path)
    async def open_request(self,payload=None,method='POST',path='/v1/chat/completions',headers=None):
        attempts=set(); last=None
        while len(attempts)<max(1,len(self.states)):
            s=await self.acquire(); marker=id(s)
            if marker in attempts: break
            attempts.add(marker); client=httpx.AsyncClient(timeout=httpx.Timeout(180,connect=20)); h={'Authorization':f'Bearer {s.key}','Accept':'text/event-stream'}; h.update(headers or {})
            try: response=await client.send(client.build_request(method,self._url(path),json=dict(payload) if payload is not None else None,headers=h),stream=True)
            except Exception as exc: await client.aclose(); await self.mark_failure(s,599); last=UpstreamError(502,str(exc).encode()); continue
            if response.status_code>=400:
                body=await response.aread(); heads=dict(response.headers); await response.aclose(); await client.aclose(); await self.mark_failure(s,response.status_code); last=UpstreamError(response.status_code,body,heads)
                if response.status_code==429 or response.status_code>=500: continue
                raise last
            return StreamHandle(client,response,s)
        if last: raise last
        raise PoolError('no available API key')
    async def iter_stream(self,h):
        try:
            async for chunk in h.response.aiter_raw(): yield chunk
            await self.mark_success(h.state)
        except Exception: await self.mark_failure(h.state,599); raise
        finally: await h.response.aclose(); await h.client.aclose()
    async def open_stream(self, payload, path='/v1/chat/completions'):
        return await self.open_request(payload, method='POST', path=path)
    async def stream_chat(self,payload):
        h=await self.open_request(payload)
        async for chunk in self.iter_stream(h): yield chunk
    proxy_stream=stream_chat
    async def request_bytes(self,payload=None,method='GET',path='/v1/models',headers=None):
        request_headers={'Accept':'application/json'}; request_headers.update(headers or {})
        h=await self.open_request(payload,method,path,request_headers)
        try: body=await h.response.aread(); await self.mark_success(h.state); return h.response.status_code,dict(h.response.headers),body
        finally: await h.response.aclose(); await h.client.aclose()
    async def chat(self,payload):
        _,_,body=await self.request_bytes(payload,'POST','/v1/chat/completions'); return json.loads(body.decode())
    async def close(self): return None
