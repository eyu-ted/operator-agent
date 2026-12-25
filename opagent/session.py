"""The operator behind the front door: a SessionHandler made of the registry, the gate, the executor and the triggers.

Work first, answer last: ``deliver`` is answered when the event's work is done, or after ``answer_within`` seconds with
"deferred" while the work goes on (the contract allows 120 s). Everything that must not be lost was saved before the event
was acknowledged, by ``accept``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any

from opagent import clock
from opagent.context import ContextBuilder
from opagent.doorkey import DoorKey
from opagent.executor import Executor, Model
from opagent.frontdoor import Door, Event, Session
from opagent.gate import Gate
from opagent.registry import EntryError, Registry
from opagent.services.base import Services
from opagent.store import Store
from opagent.trace import Tracer
from opagent.triggers import Triggers, summary

Connect = Callable[[Session], Awaitable[Services | None]]
Intake = Callable[[Session, Services, Registry], Awaitable[None]]


async def entries_from_files(session: Session, services: Services, registry: Registry) -> None:
    """Our own business: everything comes from the YAML files, and a changed file is read again before each send."""
    registry.store.set_clock(session.session_id, clock.seconds(session.virtual_now) or 0.0, {"from_files": True})
    report = registry.load_files(session.session_id)
    for name, why in report.refused.items():
        registry.store.notice(session.session_id, f"entry refused: {name}: {why}", "registry")


class Operator:
    """``connect`` opens the session's outside world. ``intake`` fills its registries: from our files, or (Phase 3) from the
    market's policy pages. ``summarise`` shortens old messages; without it a plain cut is used."""

    def __init__(self, store: Store, registry: Registry, tracer: Tracer, model: Model, connect: Connect, *,
                 intake: Intake = entries_from_files, door_key: DoorKey | None = None, answer_within: float = 95.0,
                 start_within: float = 45.0, summarise: Callable[[str], Awaitable[str]] | None = None,
                 on_end: Callable[[str], None] | None = None, gate: Gate | None = None) -> None:
        self.store, self.registry, self.connect, self.intake = store, registry, connect, intake
        self.door_key, self.answer_within, self.start_within = door_key, answer_within, start_within
        self.on_end = on_end or (lambda why: None)
        self.gate = gate or Gate(store, registry, tracer)
        self.executor = Executor(self.gate, ContextBuilder(store, registry, summarise), model)
        self.triggers = Triggers(self.gate, self.executor)
        self.tasks: set[asyncio.Task[Any]] = set()
        self.ended: str | None = None

    # -- before the acknowledgement (called by the front door; must save or raise) --------------------
    def accept_session(self, session: Session) -> None:
        """The door's token comes only once, so it is kept (encrypted) before we say that the message arrived."""
        self.store.set_clock(session.session_id, clock.seconds(session.virtual_now) or 0.0)
        real = [asdict(d) for d in session.doors if d.url.startswith("http")]
        if self.door_key and real:
            self.door_key.save(session.session_id, real, (session.args.get("world") or {}).get("expires_at"))

    def accept(self, session_id: str, event: Event) -> None:
        self.triggers.accept(session_id, event.event_id, event.type, event.payload, event.virtual_now)

    # -- SessionHandler -----------------------------------------------------------------------------
    async def start_session(self, session: Session) -> str:
        sid = session.session_id
        if sid in self.gate.services:  # restore() already went back into this run
            return "session accepted; resumed after a restart"
        self.accept_session(session)
        made_up = bool(session.doors) and not any(d.url.startswith("http") for d in session.doors)
        services = None if made_up else await self.connect(session)
        if services is None:  # a contract check: its world is not a real address
            return "session accepted; there is no world to work in"
        self.gate.services[sid] = services
        done = await self._within(self._open(session, services), self.start_within, sid, "start")
        return "session accepted" + ("" if done else "; still reading the brief")

    async def _open(self, session: Session, services: Services) -> str:
        """Who is there, what we sell, and then the first event: the session has started."""
        sid, pipeline = session.session_id, self.gate.pipeline
        await self.intake(session, services, self.registry)
        for x in await services.leads():
            pipeline.add_lead(sid, x["lead_id"], x["company"], x.get("size"), x.get("stage") or "new")
        for p in await services.people():
            pipeline.add_person(sid, p["person_id"], p.get("lead_id"), p.get("name", ""), p.get("role", ""), p["side"])
        self.triggers.accept(sid, "session-started", "session.started", {}, session.virtual_now)
        return await self.triggers.work(sid, "session-started")

    async def on_event(self, session: Session | None, event: Event) -> tuple[str, str]:
        sid = session.session_id if session else event.session_id
        self.accept(sid, event)  # again is harmless; a caller other than the relay did not do it yet
        done = await self._within(self.triggers.work(sid, event.event_id), self.answer_within, sid, event.event_id)
        return ("handled", done[:300]) if done else ("deferred", "saved; the work goes on")

    async def on_webhook(self, item: dict[str, Any]) -> None:
        """The owner's decisions arrive here, sometimes twice, and not in the run's own time."""
        sid = str(item.get("run_id") or self.store.latest_session() or "")
        body = item.get("body") or {}
        payload = body.get("data") if isinstance(body.get("data"), dict) else body
        event_id = str(item.get("webhook_id") or item.get("message_id"))
        self.triggers.accept(sid, event_id, str(item.get("type") or body.get("type") or "webhook"), payload, None)
        self._spawn(self.triggers.work(sid, event_id), sid, event_id)

    async def on_stop(self, session_id: str | None, reason: str) -> None:
        """The flag is on disk already. Wait for the one call that may be on its way, so that after our answer nothing moves."""
        if session_id:
            still = not await self.gate.quiet(session_id, 10.0)
            self.gate.tracer.write(session_id, step="stop", outcome="call still in flight" if still else "quiet", reason=reason)

    def status(self, session_id: str | None) -> dict[str, Any]:
        return summary(self.gate, session_id) if session_id else {"note": "idle"}

    # -- after a restart ----------------------------------------------------------------------------
    async def restore(self) -> Session | None:
        """Go back into the run we were in: same session, same door, and the work that was left."""
        held = self.door_key.load() if self.door_key else None
        if held is None:
            return None
        sid = held["session_id"]
        session = Session(sid, sid, None, None, clock.text(self.store.now(sid)), None, [Door(**d) for d in held["doors"]],
                          {"world": {"expires_at": clock.text(held["expires_at"])}})
        await self.go_back_in(session)
        return session

    async def go_back_in(self, session: Session) -> None:
        sid = session.session_id
        services = await self.connect(session)
        if services is None:
            return
        self.gate.services[sid] = services
        if self.store.info(sid).get("from_files"):
            self.registry.load_files(sid)

        async def go_on() -> str:
            opened = self.store.event(sid, "session-started")
            if opened is None:  # it died while it was reading the brief
                return await self._open(session, services)
            return "; ".join(await self.triggers.beat(sid))

        self._spawn(go_on(), sid, "restart")

    def end_session(self, session_id: str, why: str) -> None:
        """The run is over: the token goes, whatever else happens."""
        if self.door_key:
            self.door_key.delete()
        self.gate.services.pop(session_id, None)
        if self.ended is None:
            self.ended = why
            self.on_end(why)

    # -- plumbing -----------------------------------------------------------------------------------
    async def _within(self, work: Awaitable[str], seconds: float, sid: str, ref: str) -> str | None:
        """The result, or None when it takes longer; the work then goes on in the background."""
        task = self._spawn(work, sid, ref)
        done, _ = await asyncio.wait({task}, timeout=seconds)
        return (task.result() or "done") if done else None

    def _spawn(self, work: Awaitable[str], sid: str, ref: str) -> asyncio.Task[str]:
        async def guarded() -> str:
            started = time.time()
            try:
                return await work
            except EntryError as exc:
                why = str(exc)
            except Exception as exc:  # noqa: BLE001 - the event stays open and is tried again at the next one
                why = repr(exc)
            self.gate.tracer.write(sid, step="work", outcome="error", reason=why[:500], trigger=ref,
                                   seconds=round(time.time() - started, 1))
            return f"not finished: {why[:120]}"

        task = asyncio.get_running_loop().create_task(guarded())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task
