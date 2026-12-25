# Copied from halden-factory (Week 2, ours): factory/relay.py. Changed: hands items to any handler object; the handler saves
# an item before it is acknowledged, and items a crash left unanswered are done again.
"""The relay worker: how Sim Hours reaches an agent that runs on a laptop.

The agent connects OUT to Sim Hours' relay MCP server (SIMHOURS_RELAY_URL, Bearer SIMHOURS_RELAY_KEY) and loops:

    endpoint_inbox_next (long-poll) -> endpoint_inbox_ack -> do the work -> endpoint_reply

This file knows the inbox and nothing about the contract: every item (a contract tool call, a health check, a
webhook, a probe) goes to ``handler.handle(item)``, which returns {"output": ...} or {"error": {"code", "message"}}.

Each item is handled in its own task, so slow work never blocks the next item. A message_id that comes again gets
the first answer again; work never runs twice for it.
"""

from __future__ import annotations

import asyncio
import time
import traceback
from collections.abc import Callable, Collection, MutableMapping
from pathlib import Path
from typing import Any, Protocol

import httpx

from opagent import logs
from opagent.world import WorldClient, WorldError


class Handler(Protocol):
    async def handle(self, item: dict[str, Any]) -> dict[str, Any]: ...


class RelayWorker:
    """``ack_tools``: the contract tools that may be slow. They are acknowledged before the work starts; quick items
    are answered at once, without the extra round trip.

    ``answers``: message_id -> the reply we sent. In memory by default, so it is lost on a restart; pass a mapping
    that saves to disk to keep "same message, same answer" across a crash.
    """

    def __init__(self, handler: Handler, url: str, key: str, *, log_path: Path, pollers: int = 1,
                 client: Any | None = None, wait_s: float = 20, ack_tools: Collection[str] = ("deliver",),
                 answers: MutableMapping[str, dict[str, Any]] | None = None, on_ready: Callable[[str], None] | None = None) -> None:
        self.on_ready = on_ready or (lambda line: None)
        self.handler, self.pollers, self.wait_s = handler, pollers, wait_s
        self.log_path, self.ack_tools = log_path, frozenset(ack_tools)
        # Each poller has its own MCP session, and replies use another one, so a 20-second long-poll
        # can never hold up an answer (the relay may serve one session's requests one at a time).
        if client is not None:
            self.client = client
            self.poll_clients = [client] * pollers
        else:
            self.client = WorldClient(url, key, log_path=None, who="relay-reply", timeout=20, attempts=5)
            self.poll_clients = [WorldClient(url, key, log_path=None, who=f"relay-poll-{i}",
                                             timeout=self.wait_s + 20, attempts=1) for i in range(pollers)]
        self.answers: MutableMapping[str, dict[str, Any]] = {} if answers is None else answers
        self.inflight: dict[str, asyncio.Task[Any]] = {}
        self.stopping = False
        self.last_poll_ok: float | None = None

    # -- the loop ---------------------------------------------------------------------------------
    async def run(self) -> None:
        await self._open()
        await asyncio.gather(*(self._poll(i) for i in range(self.pollers)))

    async def _open(self) -> None:
        """Log in for answering before we take work. The first login once took 17 s, and a health check allows 5."""
        started = time.time()
        for wait in (1.0, 2.0, 0.0):
            if self.stopping:
                return
            try:
                await self.client.initialize()
                self.on_ready(f"ready after {time.time() - started:.1f} s: taking work from the relay")
                return
            except (httpx.HTTPError, WorldError) as exc:
                logs.append(self.log_path, {"event": "open_error", "error": repr(exc)[:300]})
                await asyncio.sleep(wait)
        self.on_ready("the relay does not answer yet: trying on")  # every call logs in by itself when it can

    async def stop(self) -> None:
        self.stopping = True

    async def redo(self, items: list[dict[str, Any]]) -> None:
        """Items an earlier process acknowledged and never answered (Store.unanswered)."""
        for item in items:
            mid = str(item["message_id"])
            if mid not in self.inflight:
                task = asyncio.get_running_loop().create_task(self.process(item))
                self.inflight[mid] = task
                task.add_done_callback(lambda _t, m=mid: self.inflight.pop(m, None))

    async def _poll(self, n: int) -> None:
        backoff = 1.0
        while not self.stopping:
            try:
                got = await self.poll_clients[n].call("endpoint_inbox_next", {"wait_s": self.wait_s}, retry=False)
                self.last_poll_ok, backoff = time.time(), 1.0
            except Exception as exc:  # noqa: BLE001 - keep polling whatever happens
                logs.append(self.log_path, {"event": "poll_error", "poller": n, "error": repr(exc)[:300]})
                await asyncio.sleep(backoff)
                backoff = min(15.0, backoff * 2)
                continue
            item = self._item_of(got)
            if item is None:
                continue
            mid = str(item["message_id"])
            if mid in self.inflight:  # the same message being handled: its first handler replies
                continue
            task = asyncio.get_running_loop().create_task(self.process(item))
            self.inflight[mid] = task
            task.add_done_callback(lambda _t, m=mid: self.inflight.pop(m, None))

    @staticmethod
    def _item_of(got: Any) -> dict[str, Any] | None:
        if not isinstance(got, dict):
            return None
        if got.get("message_id"):
            return got
        item = got.get("item")
        return item if isinstance(item, dict) and item.get("message_id") else None

    # -- one item ---------------------------------------------------------------------------------
    async def process(self, item: dict[str, Any]) -> None:
        mid = str(item["message_id"])
        started = time.time()
        logs.append(self.log_path, {"event": "item", "message_id": mid, "kind": item.get("kind"),
                                    "tool": item.get("tool"), "type": item.get("type"),
                                    "run_id": item.get("run_id"), "deadline": item.get("deadline"), "item": item})
        if mid in self.answers:  # came again after we answered: the first answer again
            await self._reply(mid, self.answers[mid], started, again=True)
            return
        if item.get("kind") == "call" and item.get("tool") in self.ack_tools:
            save = getattr(self.handler, "before_ack", None)
            if save is not None:
                try:
                    save(item)
                except Exception as exc:  # noqa: BLE001 - not saved, so not acknowledged: the relay sends it again in 30 s
                    logs.append(self.log_path, {"event": "not_saved", "message_id": mid, "error": repr(exc)[:300]})
                    return
            try:
                await self.client.call("endpoint_inbox_ack", {"message_id": mid}, retry=True)
            except WorldError as exc:
                logs.append(self.log_path, {"event": "ack_error", "message_id": mid, "error": str(exc)[:300]})
        try:
            reply = await self.handler.handle(item)
        except Exception as exc:  # noqa: BLE001 - the caller gets the error's name only, never its text
            logs.append(self.log_path, {"event": "handler_error", "message_id": mid, "error": repr(exc),
                                        "trace": traceback.format_exc()[-2000:]})
            reply = {"error": {"code": "agent_error", "message": type(exc).__name__}}
        if "error" not in reply:  # an error is not kept, so the same message sent again gets another try
            self.answers[mid] = reply
        await self._reply(mid, reply, started)

    async def _reply(self, mid: str, reply: dict[str, Any], started: float, again: bool = False) -> None:
        try:
            result = await self.client.call("endpoint_reply", {"message_id": mid, **reply}, retry=True)
        except WorldError as exc:
            result = {"error": str(exc)[:300]}
        logs.append(self.log_path, {"event": "replied", "message_id": mid, "again": again,
                                    "ms": round((time.time() - started) * 1000), "reply": reply,
                                    "relay_said": result})
