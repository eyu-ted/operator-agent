# Copied from halden-factory (Week 2, ours): factory/world.py. Changed: logs in again after a lost session even on a
# single-attempt call; the login itself, and answers that are not JSON, are retried; CRLF event streams are read.
"""A small MCP client for the doors Sim Hours gives us (the relay and the world's tools): JSON-RPC over HTTP.

We do not use the SDK client here on purpose: plain httpx gives us exact control over timeouts, retries (a world
service sometimes answers 503) and logging. Answers may come back as JSON or as an SSE stream; both are handled.

The door's token goes in ``Authorization: Bearer``. Calls are logged without it.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from pathlib import Path
from typing import Any

import httpx

from opagent import logs
from opagent.config import AGENT_NAME, AGENT_VERSION

PROTOCOL_VERSION = "2025-06-18"
RETRY_STATUSES = {429, 500, 502, 503, 504}
# On 25 Dec 2026, 11 of 100 new connections to Sim Hours got no answer to their first packets: 15 s until one came, or an error after 21 s.
# A fresh connection nearly always worked at once, and a connect that failed has sent nothing, so another try is safe.
CONNECT_SECONDS, CONNECT_AGAIN = 2.0, 3


class WorldError(Exception):
    """A world tool answered with an error (isError) or the world could not be reached."""

    def __init__(self, message: str, *, retryable: bool = False, data: Any = None, session_lost: bool = False) -> None:
        super().__init__(message)
        self.retryable, self.data, self.session_lost = retryable, data, session_lost


def _parse_body(resp: httpx.Response, want_id: int) -> dict[str, Any]:
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for block in resp.text.replace("\r\n", "\n").split("\n\n"):
            data = "".join(line[5:].strip() for line in block.splitlines() if line.startswith("data:"))
            if not data:
                continue
            msg = _json(data)
            if msg.get("id") == want_id:
                return msg
        raise WorldError("no answer for our request in the event stream", retryable=True)
    return _json(resp.text)


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, dict):  # a proxy's error page with status 200, or a cut-off answer
        raise WorldError("the answer was not a JSON-RPC message", retryable=True)
    return value


def tool_result(result: dict[str, Any]) -> Any:
    """The useful value of a tools/call result: structuredContent, else the JSON (or text) of its content."""
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
    joined = "\n".join(texts)
    try:
        return json.loads(joined)
    except ValueError:
        return joined


def _looks_retryable(text: str) -> bool:
    t = text.lower()
    return any(s in t for s in ("503", "unavailable", "timeout", "timed out", "try again", "temporarily"))


def _err_retryable(err: Any) -> bool:
    """An error object worth trying again: an outage word, or the server's own failure (code "internal" or JSON-RPC
    -32603). Seen in Week 2: Sim Hours answered {"code": "internal", "message": "the call failed"} during its outage."""
    if _looks_retryable(json.dumps(err, default=str)):
        return True
    code = str(err.get("code", "") if isinstance(err, dict) else "").strip().lower()
    return code in ("internal", "internal_error", "-32603")


RETRY_WORDS = {"unavailable", "timeout", "busy", "rate_limited"}


def inner_failure(value: Any) -> tuple[bool, Any] | None:
    """A failure a world service reports inside an ok answer, as (retryable, details); None when the call worked.

    Seen in the practice market: a service answers {"status": "ok", "replayed": false, "tool": ..., "response": {...}},
    and {"status": "error", ..., "response": {"error": "lead_unknown"}} when it refuses. An outage, seen in Week 2, is
    {"status": "unavailable", "response": {"error": "service_unavailable", "status": 503}}.
    Only this envelope is judged. A record that says "failed" or "busy" about itself (an order, a calendar slot) is an
    answer, not a failure: it comes back to the caller, whether it is bare or inside ``response``.
    """
    if not isinstance(value, dict) or not isinstance(value.get("status"), str) or \
            not isinstance(value.get("response"), dict):
        return None
    status, resp = value["status"].lower(), value["response"]
    if status == "ok" and not (resp.get("error") and resp.get("ok") is not True):
        return None
    retryable = (status in RETRY_WORDS or resp.get("status") in RETRY_STATUSES
                 or _looks_retryable(json.dumps(resp, default=str)))
    return retryable, resp


class WorldClient:
    def __init__(self, mcp_url: str, token: str, *, log_path: Path | None = None, who: str = "opagent",
                 timeout: float = 30.0, attempts: int = 5, base_delay: float = 0.5,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url, self.token, self.who = mcp_url, token, who
        self.log_path, self.attempts, self.base_delay = log_path, attempts, base_delay
        logs.remember_secret(token)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=CONNECT_SECONDS),
                                      transport=transport or httpx.AsyncHTTPTransport(retries=CONNECT_AGAIN))
        self.session_id: str | None = None
        self.protocol = PROTOCOL_VERSION
        self.ids = itertools.count(1)
        self.ready = False
        self._init_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self.http.aclose()

    def _headers(self) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": self.protocol}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    async def _rpc(self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False) -> Any:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        rid = None
        if not notify:
            rid = next(self.ids)
            msg["id"] = rid
        resp = await self.http.post(self.url, json=msg, headers=self._headers())
        if sid := resp.headers.get("mcp-session-id"):
            self.session_id = sid
        if resp.status_code in RETRY_STATUSES:
            raise WorldError(f"HTTP {resp.status_code}", retryable=True)
        if self.session_id and method != "initialize" and (
                resp.status_code == 404 or resp.status_code == 400 and "session" in resp.text.lower()):
            raise WorldError(f"HTTP {resp.status_code}: session expired", retryable=True, session_lost=True)
        if resp.status_code >= 400:
            raise WorldError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        if notify:
            return None
        body = _parse_body(resp, rid)
        if "error" in body:
            err = body["error"]
            raise WorldError(f"{method}: {err.get('message')}", retryable=_err_retryable(err), data=err)
        return body.get("result")

    async def initialize(self) -> dict[str, Any]:
        async with self._init_lock:
            if self.ready:
                return {}
            result = await self._rpc("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": AGENT_NAME, "version": AGENT_VERSION},
            })
            self.protocol = (result or {}).get("protocolVersion", PROTOCOL_VERSION)
            try:
                await self._rpc("notifications/initialized", notify=True)
            except WorldError:
                pass
            self.ready = True
            return result or {}

    async def list_tools(self) -> list[dict[str, Any]]:
        for attempt in range(1, self.attempts + 1):
            try:
                return await self._list_tools()
            except (httpx.TransportError, WorldError) as exc:
                if isinstance(exc, WorldError) and exc.session_lost:
                    self.ready, self.session_id = False, None
                if attempt == self.attempts or isinstance(exc, WorldError) and not exc.retryable:
                    raise exc if isinstance(exc, WorldError) else \
                        WorldError(f"tools/list: {type(exc).__name__}", retryable=True) from exc
                await asyncio.sleep(min(8.0, self.base_delay * 2 ** (attempt - 1)))
        raise AssertionError("unreachable")

    async def _list_tools(self) -> list[dict[str, Any]]:
        await self.initialize()
        tools, cursor = [], None
        while True:
            result = await self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(result.get("tools", []))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools

    async def call(self, name: str, arguments: dict[str, Any] | None = None, *, retry: bool = True) -> Any:
        """Call one world tool. Retries 503-style failures with backoff; the caller supplies the
        idempotency_key for anything that changes the world, so a retry can never act twice."""
        arguments = arguments or {}
        attempts = self.attempts if retry else 1
        last: WorldError | None = None
        for attempt in range(1, attempts + 1):
            started = time.time()
            try:
                await self.initialize()
                result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
                if result.get("isError"):
                    text = json.dumps(tool_result(result), default=str)
                    raise WorldError(f"{name}: {text[:500]}", retryable=_looks_retryable(text),
                                     data=tool_result(result))
                value = tool_result(result)
                # Sim Hours wraps answers as {"ok", "data", "error", "grade"}: return the data, raise the error
                if isinstance(value, dict) and "ok" in value and ("data" in value or "error" in value):
                    if value.get("ok") is False:
                        err = value.get("error")
                        raise WorldError(f"{name}: {json.dumps(err, default=str)[:500]}",
                                         retryable=_err_retryable(err), data=err)
                    value = value.get("data") if value.get("data") is not None else {}
                failure = inner_failure(value)  # an outage or a refusal reported inside an ok envelope
                if failure is not None:
                    retryable, details = failure
                    raise WorldError(f"{name}: {json.dumps(details, default=str)[:500]}",
                                     retryable=retryable, data=details)
                self._log(name, arguments, attempt, started, ok=True, result=value)
                return value
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last = WorldError(f"{name}: {type(exc).__name__}", retryable=True)
            except WorldError as exc:
                last = exc
            self._log(name, arguments, attempt, started, ok=False, result=str(last))
            if last.session_lost:  # log in again on the next attempt, or on the next call
                self.ready, self.session_id = False, None
            if not last.retryable or attempt == attempts:
                break
            await asyncio.sleep(min(8.0, self.base_delay * 2 ** (attempt - 1)))
        assert last is not None
        raise last

    def _log(self, name: str, args: dict[str, Any], attempt: int, started: float, *, ok: bool, result: Any) -> None:
        if self.log_path is None:
            return
        logs.append(self.log_path, {"who": self.who, "tool": name, "args": args, "attempt": attempt,
                                    "ok": ok, "ms": round((time.time() - started) * 1000),
                                    "result": result if not isinstance(result, str) else result[:2000]})
