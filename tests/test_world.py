"""The MCP client keeps going through outages and tells a refusal from a failure worth trying again."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from opagent.world import WorldClient, WorldError

OK = {"structuredContent": {"ok": True, "data": {"sent": 1}}}


def client(answer: Callable[[dict[str, Any], int], httpx.Response | dict[str, Any]], **kw: Any
           ) -> tuple[WorldClient, list[str]]:
    """``answer(message, nth time this method was called)`` gives a result to wrap, or a whole response."""
    methods: list[str] = []

    def server(req: httpx.Request) -> httpx.Response:
        msg = json.loads(req.content)
        if "id" not in msg:
            return httpx.Response(202)
        methods.append(msg["method"])
        out = answer(msg, methods.count(msg["method"]))
        if isinstance(out, httpx.Response):
            return out
        return httpx.Response(200, headers={"mcp-session-id": f"s{methods.count('initialize')}"},
                              json={"jsonrpc": "2.0", "id": msg["id"], "result": out})

    return WorldClient("https://w.example/mcp", "world-token-0123456789", transport=httpx.MockTransport(server),
                       base_delay=0.001, **kw), methods


async def test_an_outage_is_retried_and_the_log_has_no_token(tmp_path: Path) -> None:
    def answer(msg: dict[str, Any], n: int) -> Any:
        if msg["method"] != "tools/call":
            return {}
        return [httpx.Response(503), httpx.Response(200, text="<html>bad gateway</html>"), OK][n - 1]

    c, methods = client(answer, log_path=tmp_path / "w.jsonl")
    assert await c.call("send", {"to": "a", "token": "world-token-0123456789"}) == {"sent": 1}
    assert methods.count("tools/call") == 3
    text = (tmp_path / "w.jsonl").read_text(encoding="utf-8")
    assert len(text.splitlines()) == 3 and "world-token-0123456789" not in text


async def test_an_outage_at_the_first_login_is_retried() -> None:
    def answer(msg: dict[str, Any], n: int) -> Any:
        if msg["method"] == "initialize" and n == 1:
            raise httpx.ConnectTimeout("")
        return OK if msg["method"] == "tools/call" else {"tools": [{"name": "send"}]}

    c, _ = client(answer)
    assert await c.call("send") == {"sent": 1}
    c, _ = client(answer)
    assert await c.list_tools() == [{"name": "send"}]


async def test_a_single_attempt_client_logs_in_again_after_its_session_expired() -> None:
    """The relay poller makes one attempt per call; without this it would get 404 for ever."""
    def answer(msg: dict[str, Any], n: int) -> Any:
        return (httpx.Response(404) if n == 2 else OK) if msg["method"] == "tools/call" else {}

    c, methods = client(answer, attempts=1)
    assert await c.call("next", retry=False) == {"sent": 1}
    with pytest.raises(WorldError):
        await c.call("next", retry=False)
    assert await c.call("next", retry=False) == {"sent": 1}
    assert methods.count("initialize") == 2


async def test_a_refusal_is_not_retried() -> None:
    refused = {"structuredContent": {"ok": False, "error": {"code": "opted_out"}}}
    c, methods = client(lambda msg, n: refused if msg["method"] == "tools/call" else {})
    with pytest.raises(WorldError) as e:
        await c.call("send")
    assert not e.value.retryable and e.value.data == {"code": "opted_out"}
    assert methods.count("tools/call") == 1


async def test_an_event_stream_with_crlf_lines_and_several_events_is_read() -> None:
    def answer(msg: dict[str, Any], n: int) -> Any:
        events = [{"jsonrpc": "2.0", "method": "notifications/progress"}, {"jsonrpc": "2.0", "id": msg["id"], "result": OK}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(f"event: message\r\ndata: {json.dumps(e)}\r\n\r\n" for e in events))

    c, _ = client(answer)
    assert await c.call("send") == {"sent": 1}


FIX = json.loads((Path(__file__).parent / "fixtures" / "world_answers.json").read_text(encoding="utf-8"))


async def ask(data: Any) -> tuple[Any, int]:
    """What the caller gets for one tool answer, and how many times the tool was called."""
    c, methods = client(lambda msg, n: {"structuredContent": {"ok": True, "data": data}}
                        if msg["method"] == "tools/call" else {}, attempts=2)
    try:
        return await c.call("x"), methods.count("tools/call")
    except WorldError as exc:
        return exc, methods.count("tools/call")


async def test_real_answers_of_the_practice_market_come_back_whole() -> None:
    for name in ("crm_get_lead", "calendar_list_slots", "policy_read", "world_channel_list", "view"):
        assert await ask(FIX[name]["value"]) == (FIX[name]["value"], 1)


async def test_a_record_that_failed_or_is_busy_is_an_answer_not_an_error() -> None:
    order = {"order_id": "o1", "status": "failed"}
    assert await ask(order) == (order, 1)
    assert await ask({"slot": "p-d1-1000", "status": "busy"}) == ({"slot": "p-d1-1000", "status": "busy"}, 1)
    wrapped = {**FIX["crm_get_lead"]["value"], "response": {**order, "status": "failed"}}
    assert await ask(wrapped) == (wrapped, 1)


async def test_a_refusal_or_outage_inside_the_envelope_is_an_error() -> None:
    ok = FIX["crm_get_lead"]["value"]
    exc, calls = await ask({**ok, "status": "error", "response": FIX["refused"]["data"]})
    assert isinstance(exc, WorldError) and exc.data == {"error": "lead_unknown"}
    assert not exc.retryable and calls == 1
    down = {**ok, "status": "unavailable", "response": {"error": "service_unavailable", "status": 503}}
    exc, calls = await ask(down)
    assert isinstance(exc, WorldError) and exc.retryable and calls == 2


async def test_a_connection_that_hangs_is_given_up_and_opened_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seen on 25 Dec 2026: a new connection hung for 15 s, longer than Sim Hours waits for the answer to a stop."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}}).encode()
    answer = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body
    limits: list[float | None] = []

    class Network(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host: str, port: int, timeout: float | None = None, *a: Any, **kw: Any) -> httpcore.AsyncNetworkStream:
            limits.append(timeout)
            if len(limits) < 4:
                raise httpcore.ConnectTimeout("no answer")
            return httpcore.AsyncMockStream([answer, b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n"])

        async def sleep(self, seconds: float) -> None:
            return None

    client = WorldClient("http://door.example/mcp", "token-0123456789", timeout=20)
    monkeypatch.setattr(client.http._transport._pool, "_network_backend", Network())
    await client.initialize()
    assert client.ready and len(limits) >= 4
    assert sum(x or 99 for x in limits[:4]) + 0.5 + 1.0 < 15  # the worst case still leaves time to answer a stop
    await client.aclose()
