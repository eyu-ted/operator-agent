"""The relay worker hands each inbox item to the handler once, and the same message always gets the same answer."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from opagent.relay import RelayWorker
from opagent.world import WorldError


class FakeRelay:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = list(items)
        self.log: list[tuple[str, str]] = []
        self.replies: list[dict[str, Any]] = []
        self.poll_failures: list[Exception] = []
        self.login_failures: list[Exception] = []

    async def initialize(self) -> dict[str, Any]:
        self.log.append(("login", ""))
        if self.login_failures:
            raise self.login_failures.pop(0)
        return {}

    async def call(self, name: str, args: dict[str, Any], retry: bool = True) -> Any:
        if name == "endpoint_inbox_next":
            if self.poll_failures:
                raise self.poll_failures.pop(0)
            if self.items:
                return {"item": self.items.pop(0)}
            await asyncio.sleep(0.005)
            return {"item": None}
        self.log.append((name, args["message_id"]))
        if name == "endpoint_reply":
            self.replies.append(args)
        return {"status": "accepted"}


class Handler:
    def __init__(self) -> None:
        self.seen: list[str] = []
        self.gate = asyncio.Event()

    async def handle(self, item: dict[str, Any]) -> dict[str, Any]:
        self.seen.append(item["message_id"])
        if item.get("tool") == "slow":
            await self.gate.wait()
        if item.get("tool") == "broken":
            raise RuntimeError("token=do-not-show-this-to-anyone")
        return {"output": {"n": len(self.seen), "tool": item.get("tool")}}


async def until(ok: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not ok():
            await asyncio.sleep(0.005)


async def run(fake: FakeRelay, handler: Handler, tmp_path: Path, ok: Callable[[], bool], **kw: Any) -> RelayWorker:
    worker = RelayWorker(handler, "u", "k", log_path=tmp_path / "relay.jsonl", client=fake, wait_s=0, **kw)
    task = asyncio.create_task(worker.run())
    try:
        await until(ok)
    finally:
        await worker.stop()
        await asyncio.wait_for(task, 5)
    return worker


def call(mid: str, tool: str) -> dict[str, Any]:
    return {"message_id": mid, "kind": "call", "tool": tool, "args": {}}


async def test_every_kind_of_item_reaches_the_handler_and_gets_its_reply(tmp_path: Path) -> None:
    fake, h = FakeRelay([{"message_id": "m1", "kind": "health"}, call("m2", "status"), call("m3", "deliver"),
                         {"message_id": "m4", "kind": "webhook", "type": "x"}]), Handler()
    await run(fake, h, tmp_path, lambda: len(fake.replies) == 4, pollers=2)
    assert sorted(h.seen) == ["m1", "m2", "m3", "m4"]
    assert {r["message_id"]: r["output"]["tool"] for r in fake.replies} == {"m1": None, "m2": "status",
                                                                            "m3": "deliver", "m4": None}
    # only work that may be slow is acknowledged, and before its reply
    assert [x for x in fake.log if x[1] == "m3"] == [("endpoint_inbox_ack", "m3"), ("endpoint_reply", "m3")]
    assert [x for x in fake.log if x[0] == "endpoint_inbox_ack"] == [("endpoint_inbox_ack", "m3")]


async def test_a_duplicate_message_gets_the_same_answer_and_no_second_run(tmp_path: Path) -> None:
    fake, h = FakeRelay([call("m1", "deliver")]), Handler()
    worker = await run(fake, h, tmp_path, lambda: len(fake.replies) == 1)
    await worker.process(call("m1", "deliver"))
    assert h.seen == ["m1"]
    assert len(fake.replies) == 2 and fake.replies[0] == fake.replies[1]


async def test_a_duplicate_during_the_work_does_not_start_it_again_or_block_others(tmp_path: Path) -> None:
    fake, h = FakeRelay([call("m1", "slow"), call("m1", "slow"), call("m2", "quick")]), Handler()

    def quick_done() -> bool:
        if [r["message_id"] for r in fake.replies] == ["m2"]:
            h.gate.set()  # m2 was answered while m1 was still being worked on
        return len(fake.replies) == 2

    await run(fake, h, tmp_path, quick_done)
    assert h.seen == ["m1", "m2"]
    assert [r["message_id"] for r in fake.replies] == ["m2", "m1"]


async def test_saved_answers_survive_a_new_worker(tmp_path: Path) -> None:
    saved: dict[str, dict[str, Any]] = {}
    fake, h = FakeRelay([call("m1", "deliver")]), Handler()
    await run(fake, h, tmp_path, lambda: len(fake.replies) == 1, answers=saved)
    fake.items = [call("m1", "deliver")]
    await run(fake, h, tmp_path, lambda: len(fake.replies) == 2, answers=saved)
    assert h.seen == ["m1"] and fake.replies[0] == fake.replies[1]


async def test_a_handler_failure_is_answered_without_its_text_and_polling_goes_on(tmp_path: Path) -> None:
    fake, h = FakeRelay([call("m1", "broken"), call("m2", "status")]), Handler()
    await run(fake, h, tmp_path, lambda: len(fake.replies) == 2)
    assert fake.replies[0]["error"] == {"code": "agent_error", "message": "RuntimeError"}
    assert fake.replies[1]["output"]["tool"] == "status"


async def test_polling_goes_on_through_an_outage(tmp_path: Path) -> None:
    fake, h = FakeRelay([call("m1", "status")]), Handler()
    fake.poll_failures = [WorldError("HTTP 503", retryable=True)]
    await run(fake, h, tmp_path, lambda: len(fake.replies) == 1)
    assert h.seen == ["m1"]


async def test_the_real_client_sends_the_reply_through_an_outage_and_logs_no_key(tmp_path: Path) -> None:
    """RelayWorker with its own WorldClients over a fake HTTP server: the first reply attempt meets a 503."""
    items, replies, fail = [call("m1", "status")], [], [503]

    async def server(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.001)  # a real server always gives other tasks a turn
        msg = json.loads(req.content)
        if "id" not in msg:
            return httpx.Response(202)
        result: Any = {}
        if msg["method"] == "tools/call":
            name, args = msg["params"]["name"], msg["params"]["arguments"]
            if name == "endpoint_reply":
                if fail:
                    return httpx.Response(fail.pop())
                replies.append(args)
            data = {"item": items.pop(0) if items else None} if name == "endpoint_inbox_next" else {"status": "ok"}
            result = {"structuredContent": {"ok": True, "data": data}}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

    h, log = Handler(), tmp_path / "relay.jsonl"
    worker = RelayWorker(h, "https://relay.example/mcp", "relay-key-0123456789", log_path=log, wait_s=0)
    for c in [worker.client, *worker.poll_clients]:
        c.http, c.base_delay = httpx.AsyncClient(transport=httpx.MockTransport(server)), 0.001
    task = asyncio.create_task(worker.run())
    try:
        await until(lambda: len(replies) == 1)
    finally:
        await worker.stop()
        await asyncio.wait_for(task, 5)
    assert replies == [{"message_id": "m1", "output": {"n": 1, "tool": "status"}}] and h.seen == ["m1"]
    assert "relay-key-0123456789" not in log.read_text(encoding="utf-8")


async def test_work_is_taken_only_when_we_can_answer(tmp_path: Path) -> None:
    """The first answer once took 17 s because it had to log in first, and the contract check allows 5 s."""
    fake, said = FakeRelay([call("m1", "quick")]), []
    await run(fake, Handler(), tmp_path, lambda: len(fake.replies) == 1, on_ready=said.append)
    assert fake.log[0] == ("login", "") and said[0].startswith("ready after") and len(said) == 1


async def test_a_relay_that_is_down_at_the_start_is_tried_on(tmp_path: Path, monkeypatch: Any) -> None:
    real = asyncio.sleep
    monkeypatch.setattr("opagent.relay.asyncio.sleep", lambda s: real(min(s, 0.005)))
    fake, said = FakeRelay([call("m1", "quick")]), []
    fake.login_failures = [httpx.ConnectTimeout("slow"), WorldError("HTTP 503", retryable=True), WorldError("HTTP 503", retryable=True)]
    await run(fake, Handler(), tmp_path, lambda: len(fake.replies) == 1, on_ready=said.append)
    assert said == ["the relay does not answer yet: trying on"]
    assert (tmp_path / "relay.jsonl").read_text(encoding="utf-8").count("open_error") == 3
