"""The front door: the operator contract's five tools (describe, start_session, deliver, status, stop).

It owns the promises of the contract and nothing about selling:
  - the same event, session or idempotency key always gets the first answer again, also after a restart;
  - ``stop`` is written to disk before it is answered, and blocks every later event of that session;
  - an event is saved before the relay is told that it arrived (``before_ack``), so a crash cannot lose it;
  - door tokens are registered with the log redactor first and are never in this file's tables or logs.

What to do with a session and its events is decided by a ``SessionHandler``: the probe (opagent/probe.py), or the agent
system (opagent/session.py). A handler may also have ``accept_session`` and ``accept``, which save what must not be lost.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from opagent import logs
from opagent.config import AGENT_NAME, AGENT_VERSION
from opagent.store import Store

DELIVER_STATUSES = ("handled", "deferred", "ignored")  # the check refused "rejected" and "declined"
# What describe must say for the health check to pass (found with the contract check, 25 Dec 2026).
CONTRACT = {"contract": "operator", "contract_version": "1"}


@dataclass(frozen=True)
class Door:
    """One MCP door into the world."""

    name: str
    url: str
    token: str = field(repr=False)


@dataclass
class Session:
    session_id: str
    run_id: str | None
    brief: Any
    goal: Any
    virtual_now: str | None
    client_name: str | None
    doors: list[Door]
    args: dict[str, Any]  # start_session's arguments, redacted


@dataclass(frozen=True)
class Event:
    event_id: str
    type: str
    virtual_now: str | None
    payload: dict[str, Any]
    args: dict[str, Any]  # deliver's arguments, redacted
    session_id: str = ""


class SessionHandler(Protocol):
    async def start_session(self, session: Session) -> str: ...   # a one-line message for the answer
    async def on_event(self, session: Session | None, event: Event) -> tuple[str, str]: ...  # DELIVER_STATUSES, text
    async def on_webhook(self, item: dict[str, Any]) -> None: ...
    async def on_stop(self, session_id: str | None, reason: str) -> None: ...
    def status(self, session_id: str | None) -> dict[str, Any]: ...


def find_doors(world: Any) -> list[Door]:
    """The doors in start_session's ``world``: one per token next to ``mcp_url``. Webhook secrets are not doors."""
    if not isinstance(world, dict) or not isinstance(world.get("mcp_url"), str):
        return []
    return [Door(k.lower().removesuffix("token").strip("_") or "world", world["mcp_url"], v)
            for k, v in world.items() if isinstance(v, str) and v and k.lower().endswith("token")]


def _hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


class FrontDoor:
    """``handle(item)`` is what RelayWorker calls for every inbox item."""

    def __init__(self, store: Store, handler: SessionHandler, *, log_path: Path,
                 describe: dict[str, Any] | None = None) -> None:
        self.store, self.handler, self.log_path = store, handler, log_path
        self.extra = describe or {}
        self.sessions: dict[str, Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self.boot = uuid.uuid4().hex[:8]

    async def handle(self, item: dict[str, Any]) -> dict[str, Any]:
        kind, args = item.get("kind"), item.get("args") or {}
        if kind in ("call", "health"):
            tool = item.get("tool") or ("describe" if kind == "health" else None)
            method = {"describe": self.describe, "start_session": self.start_session, "deliver": self.deliver,
                      "status": self.status, "stop": self.stop}.get(str(tool))
            if method is None:
                return {"error": {"code": "unknown_tool", "message": f"no tool {tool!r}"}}
            return {"output": await method(args, item)}
        if kind == "webhook":
            async def work() -> dict[str, Any]:
                await self.handler.on_webhook(logs.redact(item))
                return {}

            hook = str(item.get("webhook_id") or item["message_id"])
            return {"output": await self._once("webhook", f"webhook:{hook}", item.get("body") or {}, work)}
        if kind == "probe":
            return {"output": {"status": 200, "body": {"ok": True, "name": AGENT_NAME}}}
        return {"error": {"code": "unknown_kind", "message": f"no handler for {kind!r}"}}

    # -- the five tools ---------------------------------------------------------------------------
    async def describe(self, args: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        return {**CONTRACT, "name": AGENT_NAME, "version": AGENT_VERSION, **self.extra}

    def before_ack(self, item: dict[str, Any]) -> None:
        """Save what must survive a crash, before the relay forgets the message. Raises when it cannot be saved: then the
        message is not acknowledged and comes again."""
        args, mid = item.get("args") or {}, str(item["message_id"])
        if item.get("tool") == "start_session":
            session = self._session(args, item)
            if hasattr(self.handler, "accept_session"):
                self.handler.accept_session(session)
        elif item.get("tool") == "deliver" and hasattr(self.handler, "accept"):
            sid, event = self._event(args, item)
            self.handler.accept(sid, event)
        self.store.accept(mid, logs.redact(item))

    def _event(self, args: dict[str, Any], item: dict[str, Any]) -> tuple[str, Event]:
        sid, clean = self._scope(None, item), logs.redact(args)
        return sid, Event(str(args.get("event_id") or item["message_id"]), str(args.get("kind") or ""), args.get("virtual_now"),
                          clean.get("payload") or {}, clean, sid)

    def _session(self, args: dict[str, Any], item: dict[str, Any]) -> Session:
        sid = self._scope(args.get("run_id"), item)
        clean = logs.redact(args)  # also teaches the redactor the tokens, before anything can log them
        for door in (doors := find_doors(args.get("world"))):
            logs.remember_secret(door.token)
        return self.sessions.setdefault(sid, Session(
            sid, args.get("run_id") or item.get("run_id"), args.get("brief"), args.get("goal"),
            args.get("virtual_now"), args.get("client_name"), doors, clean))

    async def start_session(self, args: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        session = self._session(args, item)
        sid = session.session_id

        async def work() -> dict[str, Any]:
            if self.store.stopped(sid):
                return {"accepted": False, "session_id": sid, "message": "stopped by the owner; resume first"}
            self.store.open_session(sid, session.run_id)
            return {"accepted": True, "session_id": sid, "message": await self.handler.start_session(session)}

        return await self._once("start_session", f"start_session:{sid}", args, work)

    async def deliver(self, args: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        sid, event = self._event(args, item)
        eid = event.event_id

        async def work() -> dict[str, Any]:
            if self.store.stopped(sid):
                return {"event_id": eid, "status": "ignored", "summary": "stopped: no action was taken"}
            status, summary = await self.handler.on_event(self.sessions.get(sid), event)
            return {"event_id": eid, "status": status, "summary": summary}

        return await self._once("deliver", f"deliver:{sid}:{eid}", args, work)

    async def status(self, args: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        sid = self._scope(None, item)
        state = "stopped" if self.store.stopped(sid) else "working" if self.store.latest_session() else "idle"
        return {"state": state, **self.handler.status(sid)}

    async def stop(self, args: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        """The kill switch. It always stops, also when this stop_id was seen before (somebody may have resumed)."""
        sid = self._scope(None, item)
        reason = str(args.get("reason") or "")
        self.store.stop(sid, reason)  # on disk before anything else

        async def work() -> dict[str, Any]:
            await self.handler.on_stop(sid, reason)
            return {"stopped": True, "message": "no action will be taken until the owner resumes"}

        return await self._once("stop", f"stop:{sid}:{args.get('stop_id') or item['message_id']}", args, work)

    # -- helpers ----------------------------------------------------------------------------------
    def _scope(self, run_id: str | None, item: dict[str, Any]) -> str:
        """The session an item belongs to. In a run the item names it (item.run_id); start_session also has run_id.

        A contract check has no run and always sends the same ids ("check-run_id", "check-event_id"), so its keys are
        tied to this process: each check after a restart tests the code that runs now, not answers saved long ago."""
        if item.get("run_id"):
            return str(item["run_id"])
        if run_id and not run_id.startswith("check-"):
            return run_id
        return f"check-{self.boot}"

    async def _once(self, tool: str, key: str, args: dict[str, Any], work: Any) -> dict[str, Any]:
        """The first output for this key, for ever. A failure is not kept, so a repeat may try again."""
        async with self._locks.setdefault(key, asyncio.Lock()):
            digest = _hash(args)
            first = self.store.first_output(key)
            if first is not None:
                if first[0] != digest:
                    logs.append(self.log_path, {"event": "same_key_other_args", "tool": tool, "key": key})
                return first[1]
            return self.store.save_output(key, tool, digest, await work())
