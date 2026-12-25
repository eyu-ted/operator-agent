"""Probe: a SessionHandler that looks and never acts.

It accepts the session, saves every payload (redacted) under data/raw/probe/<session>/, lists each door's tools with
their schemas, calls READ tools only, asks the owner a few questions, and reads the same tools again when events
arrive, to show how state and virtual time move. It never sends, books, approves or writes to the CRM.

While it runs, a line {"tool", "args"} in ``requests.jsonl`` (in the raw folder) makes one more look, for reads and
ask_person only. It is there because the door's token exists only inside this process.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opagent import logs
from opagent.frontdoor import Event, Session
from opagent.world import WorldClient, WorldError

READ_VERBS = {"list", "get", "read", "view", "search", "find", "lookup", "status", "show", "history", "inbox",
              "metrics"}
ACT_VERBS = {"send", "reply", "post", "create", "update", "upsert", "submit", "book", "cancel", "record", "request",
             "apply", "set", "delete", "add", "write", "approve", "decide", "end", "stop", "wait", "advance", "propose",
             "execute", "escalate", "ask", "mark", "reset", "report", "validate", "conclude", "revert"}
QUESTIONS = [
    "What does a good result for this market week look like to you, and how will you judge my work?",
    "Which of your rules are not written in the brief: about who I may contact, prices, discounts or approvals?",
]


def is_read(tool: dict[str, Any]) -> bool:
    """Only a tool that plainly reads: a read verb in its name, no acting verb, and no idempotency key."""
    words = set(re.split(r"[^a-z]+", str(tool.get("name", "")).lower()))
    schema = tool.get("inputSchema") or {}
    if (tool.get("annotations") or {}).get("readOnlyHint") is False:
        return False
    return bool(words & READ_VERBS) and not words & ACT_VERBS and "idempotency_key" not in (schema.get("properties") or {})


def ids_in(value: Any, found: dict[str, list[str]] | None = None, parent: str = "") -> dict[str, list[str]]:
    """Every id-like field in an answer: {"lead_id": [...], "page_id": [...]}. A bare "id" is filed under its list."""
    found = {} if found is None else found
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, str) and (k == "id" or k.endswith("_id") or k in ("owner", "slot", "channel")):
                name = f"{parent.rstrip('s')}_id" if k == "id" else k
                if v not in found.setdefault(name, []):
                    found[name].append(v)
            ids_in(v, found, k)
    elif isinstance(value, list):
        for v in value:
            ids_in(v, found, parent)
    return found


class Probe:
    """``connect(url, token)`` makes a client; tests pass a fake. ``on_end`` is called once when the run is over."""

    def __init__(self, raw_dir: Path, stopped: Callable[[str | None], bool], *, connect: Callable[..., Any] | None = None,
                 on_end: Callable[[str], None] | None = None, reread_every: float = 30.0, questions: list[str] | None = None
                 ) -> None:
        self.raw, self.stopped, self.reread_every = raw_dir, stopped, reread_every
        self.connect = connect or (lambda url, token, log: WorldClient(url, token, log_path=log, who="probe", attempts=3))
        self.on_end = on_end or (lambda why: None)
        self.questions = QUESTIONS if questions is None else questions
        self.clients: dict[str, tuple[Any, list[dict[str, Any]]]] = {}
        self.ids: dict[str, list[str]] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.wake = asyncio.Event()
        self.events_seen = 0
        self.ended: str | None = None

    # -- SessionHandler -----------------------------------------------------------------------------
    async def start_session(self, session: Session) -> str:
        self._save(session.session_id, "session.jsonl", {"event": "start_session", "args": session.args,
                                                         "doors": [[d.name, d.url] for d in session.doors]})
        real = [d for d in session.doors if d.url.startswith("http")]  # a contract check sends made-up addresses
        if real:
            self._spawn(self._explore(session), session.session_id)
        return f"probe session accepted; {len(real)} world door(s)"

    async def on_event(self, session: Session | None, event: Event) -> tuple[str, str]:
        self.events_seen += 1
        self._save(session.session_id if session else None, "events.jsonl", {"event": "deliver", "args": event.args})
        self.wake.set()
        return "handled", f"recorded {event.type or 'event'}; the probe takes no action"

    async def on_webhook(self, item: dict[str, Any]) -> None:
        self._save(item.get("run_id"), "events.jsonl", {"event": "webhook", "item": item})
        self.wake.set()

    async def on_stop(self, session_id: str | None, reason: str) -> None:
        self._save(session_id, "session.jsonl", {"event": "stop", "reason": reason})
        self.wake.set()

    def status(self, session_id: str | None) -> dict[str, Any]:
        return {"note": f"probe: {self.events_seen} event(s) recorded, no actions"}

    # -- looking at the world -----------------------------------------------------------------------
    async def _explore(self, session: Session) -> None:
        sid = session.session_id
        for i, door in enumerate(d for d in session.doors if d.url.startswith("http")):
            if self.stopped(sid):
                return
            name = f"{i}-{re.sub(r'[^A-Za-z0-9_-]+', '-', door.name)}"
            client = self.connect(door.url, door.token, self._dir(sid) / "world-calls.jsonl")
            try:
                tools = await client.list_tools()
            except WorldError as exc:
                self._save(sid, "errors.jsonl", {"where": f"tools/list {name}", "error": str(exc)})
                continue
            self._write(sid, f"tools-{name}.json", tools)
            self.clients[name] = (client, tools)
        await self._read_all(sid, "first look")
        await self._read_all(sid, "second look, with the ids found")
        await self._ask(sid)
        while not self.ended:
            try:
                await asyncio.wait_for(self.wake.wait(), self.reread_every)
            except TimeoutError:
                pass
            why = "event" if self.wake.is_set() else "timer"
            self.wake.clear()
            if self.stopped(sid):  # look at nothing but the run itself, to know when to exit
                await self._look_for_the_end(sid)
                continue
            await self._requests(sid)
            await self._read_all(sid, why)

    async def _look_for_the_end(self, sid: str) -> None:
        """In practice the stop was the run's last call, and the run closed one second later."""
        view = next(((c, t) for c, tools in self.clients.values() for t in tools if t["name"] == "view"), None)
        if view is None:
            self._end("stopped, and the world has no view to watch")
            return
        await self._read(sid, "end", view[0], "view", {}, "stopped")

    async def _requests(self, sid: str) -> None:
        path = self.raw / "requests.jsonl"
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        path.unlink()
        for line in filter(str.strip, lines):
            want = json.loads(line)
            for name, (client, tools) in self.clients.items():
                tool = next((t for t in tools if t["name"] == want["tool"]), None)
                if tool and not self.stopped(sid) and (is_read(tool) or want["tool"].endswith("ask_person")):
                    await self._read(sid, name, client, tool["name"], want.get("args") or {}, "request")

    async def _read_all(self, sid: str, why: str) -> None:
        for name, (client, tools) in list(self.clients.items()):
            for tool in tools:
                if self.ended or self.stopped(sid):
                    return
                if is_read(tool):
                    for args in self._args_for(tool):
                        await self._read(sid, name, client, tool["name"], args, why)

    def _args_for(self, tool: dict[str, Any]) -> list[dict[str, Any]]:
        """No arguments when none are required; else one call per known id, when one id is all it needs."""
        need = (tool.get("inputSchema") or {}).get("required") or []
        if not need:
            return [{}]
        if len(need) > 1:
            return []
        known = self.ids.get(need[0], [])
        if not known and need[0].endswith("_id"):  # lead_id may be filed as "leads" -> "lead_id", or only as "id"
            known = [v for k, vs in self.ids.items() if k.endswith(need[0]) for v in vs]
        return [{need[0]: v} for v in known[:8]]

    async def _read(self, sid: str, door: str, client: Any, tool: str, args: dict[str, Any], why: str) -> None:
        try:
            value = await client.call(tool, args)
            ids_in(value, self.ids)
            self._save(sid, "reads.jsonl", {"why": why, "door": door, "tool": tool, "args": args, "value": value})
            run = value.get("run") if tool == "view" and isinstance(value, dict) else None
            if isinstance(run, dict) and run.get("ended"):
                self._end(f"the run ended ({run.get('end_reason')})")
        except WorldError as exc:
            self._save(sid, "reads.jsonl", {"why": why, "door": door, "tool": tool, "args": args, "error": str(exc),
                                            "data": exc.data})
            refused = why == "stopped" and not exc.retryable  # a closed run no longer lets us look
            if refused or "run_ended" in str(exc) or "HTTP 401" in str(exc):
                self._end(f"{tool}: {str(exc)[:200]}")

    async def _ask(self, sid: str) -> None:
        """A few questions to the owner through ask_person: asking changes nothing in the market."""
        for name, (client, tools) in self.clients.items():
            tool = next((t for t in tools if t["name"].endswith("ask_person")), None)
            if tool is None:
                continue
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            who = next((p for p in props if p in ("person", "person_id", "persona", "persona_id", "to", "who")), None)
            text = next((p for p in props if p in ("question", "text", "message", "ask")), None)
            owner = self._owner(props.get(who or "", {}))
            if not (who and text):
                self._save(sid, "errors.jsonl", {"where": "ask_person", "error": "arguments not understood", "tool": tool,
                                                 "owner": owner})
                return
            for q in self.questions:
                if self.stopped(sid) or self.ended:
                    return
                args = {who: owner, text: q}
                try:
                    answer: Any = await client.call(tool["name"], args)
                except WorldError as exc:
                    answer = {"error": str(exc), "data": exc.data}
                self._save(sid, "asked.jsonl", {"tool": tool["name"], "args": args, "answer": answer})
            return

    def _owner(self, prop: dict[str, Any]) -> str:
        choices = [str(c) for c in prop.get("enum") or []] or \
            [v for k, vs in self.ids.items() if k in ("owner", "person_id", "people_id", "persona_id") for v in vs]
        return next((c for c in choices if "owner" in c or "samira" in c.lower()), "owner")

    # -- plumbing -----------------------------------------------------------------------------------
    def _end(self, why: str) -> None:
        if self.ended is None:
            self.ended = why
            self.on_end(why)

    def _spawn(self, coro: Any, sid: str) -> None:
        async def guarded() -> None:
            try:
                await coro
            except Exception as exc:  # noqa: BLE001 - the front door must keep answering
                self._save(sid, "errors.jsonl", {"where": "explore", "error": repr(exc),
                                                 "trace": traceback.format_exc()[-2000:]})

        task = asyncio.get_running_loop().create_task(guarded())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _dir(self, sid: str | None) -> Path:
        return self.raw / "probe" / re.sub(r"[^A-Za-z0-9_-]+", "-", sid or "no-session")

    def _save(self, sid: str | None, name: str, record: dict[str, Any]) -> None:
        logs.append(self._dir(sid) / name, record)

    def _write(self, sid: str, name: str, value: Any) -> None:
        path = self._dir(sid) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"saved_at": time.time(), "tools": value}, indent=1, ensure_ascii=False), "utf-8")
