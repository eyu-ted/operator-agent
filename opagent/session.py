"""The operator behind the front door: a SessionHandler made of the registry, the gate, the executor and the triggers.

Work first, answer last: ``deliver`` is answered when the event's work is done, or after ``answer_within`` seconds with
"deferred" while the work goes on (the contract allows 120 s). Everything that must not be lost was saved before the event
was acknowledged, by ``accept``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from opagent import clock
from opagent.context import ContextBuilder
from opagent.doorkey import DoorKey
from opagent.executor import Executor, Model
from opagent.frontdoor import Door, Event, Session
from opagent.gate import Gate
from opagent.market import Market
from opagent.reader import Reader
from opagent.registry import EntryError, Registry
from opagent.services.base import ServiceDown, Services
from opagent.store import Store
from opagent.trace import Tracer
from opagent.triggers import Triggers, summary

NO_WORLD = "there is no world to work in"
Connect = Callable[[Session], Awaitable[Services | None]]
Intake = Callable[[Session, Services, Registry], Awaitable[None]]


async def entries_from_files(session: Session, services: Services, registry: Registry) -> None:
    """Our own business: everything comes from the YAML files, and a changed file is read again before each send."""
    registry.store.set_clock(session.session_id, clock.seconds(session.virtual_now) or 0.0, {**registry.store.info(session.session_id), "from_files": True})
    report = registry.load_files(session.session_id)
    for name, why in report.refused.items():
        registry.store.notice(session.session_id, f"entry refused: {name}: {why}", "registry")


def market_operator(store: Store, traces: Path, model: Any, connect: Connect, **more: Any) -> Operator:
    """The operator for a market we were sent into: its registries are filled from the market itself."""
    registry, tracer, reader = Registry(store), Tracer(store, traces), Reader(model)
    gate = Gate(store, registry, tracer, wait_s=more.pop("wait_s", 1.0))
    # Sim Hours gives a start 60 s. At 50 only 4 to 6 were left for a slow line; the reading goes on after the answer in any case.
    return Operator(store, registry, tracer, model, connect, gate=gate, market=Market(gate, reader), reader=reader,
                    summarise=reader.summary, start_within=40.0, **more)


def business_operator(store: Store, traces: Path, model: Any, connect: Connect, **more: Any) -> Operator:
    """The operator for our own business: the same gate, agents and triggers; its registries are filled from the files in registry/."""
    registry, tracer, reader = Registry(store), Tracer(store, traces), Reader(model)
    gate = Gate(store, registry, tracer, wait_s=more.pop("wait_s", 1.0))
    return Operator(store, registry, tracer, model, connect, gate=gate, reader=reader, summarise=reader.summary, **more)


class Operator:
    """``connect`` opens the session's outside world. ``intake`` fills its registries: from our files, or ``market`` reads them from the
    market's pages and people. ``summarise`` shortens old messages; without it a plain cut is used."""

    def __init__(self, store: Store, registry: Registry, tracer: Tracer, model: Model, connect: Connect, *,
                 intake: Intake = entries_from_files, door_key: DoorKey | None = None, answer_within: float = 95.0,
                 start_within: float = 45.0, summarise: Callable[[str], Awaitable[str]] | None = None,
                 on_end: Callable[[str], None] | None = None, gate: Gate | None = None, market: Market | None = None,
                 reader: Reader | None = None, look_every: float = 60.0) -> None:
        self.store, self.registry, self.connect, self.intake = store, registry, connect, intake
        self.door_key, self.answer_within, self.start_within = door_key, answer_within, start_within
        self.on_end = on_end or (lambda why: None)
        self.gate = gate or Gate(store, registry, tracer)
        self.executor = Executor(self.gate, ContextBuilder(store, registry, summarise), model)
        self.triggers = Triggers(self.gate, self.executor, reader)
        self.market, self.look_every = market, look_every
        self.opening: dict[str, asyncio.Task[str]] = {}  # session -> reading the brief; events wait for it
        self.tasks: set[asyncio.Task[Any]] = set()
        self.watching: asyncio.Task[str] | None = None
        self.ended: str | None = None
        self.again_after = (2.0, 5.0, 10.0, 20.0)  # seconds between tries when the market does not answer at the start
        self._no_world: set[str] = set()  # sessions of a contract check
        self._over: set[str] = set()  # sessions whose run has ended

    # -- before the acknowledgement (called by the front door; must save or raise) --------------------
    def accept_session(self, session: Session) -> None:
        """The door's token comes only once, so it is kept (encrypted) before we say that the message arrived."""
        sid, now = session.session_id, clock.seconds(session.virtual_now) or 0.0
        self.store.set_clock(sid, now)
        self.store.set_clock(sid, now, {**self.store.info(sid), "start": {  # a restarted process needs these to know who we work for
            "client_name": session.client_name, "goal": session.goal, "products": session.args.get("products")}})
        real = [asdict(d) for d in session.doors if d.url.startswith("http")]
        if self.door_key and real:
            self.door_key.save(session.session_id, real, (session.args.get("world") or {}).get("expires_at"))

    def accept(self, session_id: str, event: Event) -> None:
        self.triggers.accept(session_id, event.event_id, event.type, event.payload, event.virtual_now)

    # -- SessionHandler -----------------------------------------------------------------------------
    async def start_session(self, session: Session) -> str:
        sid = session.session_id
        if sid in self.opening:  # restore() already went back into this run
            return "session accepted; resumed after a restart"
        self.accept_session(session)
        if bool(session.doors) and not any(d.url.startswith("http") for d in session.doors):
            return "session accepted; there is no world to work in"  # a contract check: its world is not a real address
        self.opening[sid] = self._spawn(self._begin(session, self._open), sid, "start")
        self._watch(sid)
        done, _ = await asyncio.wait({self.opening[sid]}, timeout=self.start_within)
        if done and self.opening[sid].result() == NO_WORLD:
            return f"session accepted; {NO_WORLD}"
        return "session accepted" + ("" if done else "; still reading the brief")

    async def _begin(self, session: Session, go: Callable[[Session, Services], Awaitable[str]]) -> str:
        """Through the door and to work. An outage at this moment is waited out for a while; after that every event tries again."""
        sid = session.session_id
        for wait in (*self.again_after, None):
            try:
                services = self.gate.services.get(sid) or await self.connect(session)
                if services is None:
                    self._no_world.add(sid)
                    return NO_WORLD
                self.gate.services[sid] = services
                return await go(session, services)
            except ServiceDown as exc:
                if wait is None or self.store.stopped(sid):
                    raise
                self.gate.tracer.write(sid, step="work", outcome="waiting", reason=f"an outage at the start: {exc}"[:300], trigger="start")
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _open(self, session: Session, services: Services) -> str:
        """Who is there, what we sell, and then the first event: the session has started."""
        sid, pipeline = session.session_id, self.gate.pipeline
        if self.market:
            await self.market.open(session, services)
            for e in self.store.rows("SELECT event_id, payload, virtual_at FROM events WHERE session_id=? AND kind='owner.changed' ORDER BY "
                                     "virtual_at, rowid", sid):  # it arrived before we knew the product
                self.triggers.owner_changed(sid, e["event_id"], json.loads(e["payload"]), e["virtual_at"])
        else:
            await self.intake(session, services, self.registry)
            for x in await services.leads():
                pipeline.add_lead(sid, x["lead_id"], x["company"], x.get("size"), x.get("stage") or "new", str(x.get("about") or ""))
            for p in await services.people():
                pipeline.add_person(sid, p["person_id"], p.get("lead_id"), p.get("name", ""), p.get("role", ""), p["side"])
        self.triggers.accept(sid, "session-started", "session.started", {}, session.virtual_now)
        return await self.triggers.work(sid, "session-started")

    async def on_event(self, session: Session | None, event: Event) -> tuple[str, str]:
        sid = session.session_id if session else event.session_id
        self.accept(sid, event)  # again is harmless; a caller other than the relay did not do it yet
        done = await self._within(self._work(session, sid, event.event_id), self.answer_within, sid, event.event_id)
        return ("handled", done[:300]) if done else ("deferred", "saved; the work goes on")

    async def on_webhook(self, item: dict[str, Any]) -> None:
        """The owner's decisions arrive here, sometimes twice, and not in the run's own time."""
        sid = str(item.get("run_id") or self.store.latest_session() or "")
        body = item.get("body") or {}
        payload = body.get("data") if isinstance(body.get("data"), dict) else body
        event_id = str(item.get("webhook_id") or item.get("message_id"))
        self.triggers.accept(sid, event_id, str(item.get("type") or body.get("type") or "webhook"), payload, None)
        self._spawn(self._work(None, sid, event_id), sid, event_id)

    async def _work(self, session: Session | None, sid: str, event_id: str) -> str:
        """An event is worked on when the brief has been read. If reading failed (an outage), it is tried again first."""
        opening = self.opening.get(sid)
        if opening:
            await asyncio.wait({opening})
            if session and sid not in self._no_world and self.store.event(sid, "session-started") is None and not self.store.stopped(sid) and \
                    self.opening.get(sid) is opening:  # reading the brief failed; the first event that comes tries again, the others wait
                self.opening[sid] = opening = self._spawn(self._begin(session, self._open), sid, "start again")
            opening = self.opening[sid]
            await asyncio.wait({opening})
        return await self.triggers.work(sid, event_id)

    def _watch(self, sid: str) -> None:
        """Nobody tells us that a run is over, so look now and then: often after a stop, rarely before."""
        async def look() -> str:
            while sid in self.gate.services or (sid in self.opening and sid not in self._no_world | self._over):
                for _ in range(max(1, int(self.look_every))):
                    await asyncio.sleep(min(1.0, self.look_every))
                    if self.store.stopped(sid):
                        await asyncio.sleep(min(3.0, self.look_every))
                        break
                try:
                    state = await self.gate.services[sid].run_state()
                except (ServiceDown, KeyError):
                    continue
                if state["ended"]:
                    self.end_session(sid, state["why"] or "run ended")
            return "ended"

        self.watching = asyncio.get_running_loop().create_task(look())  # not in ``tasks``: it is no work to wait for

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
        began = self.store.info(sid).get("start") or {}
        session = Session(sid, sid, None, began.get("goal"), clock.text(self.store.now(sid)), began.get("client_name"), [Door(**d) for d in held["doors"]],
                          {"world": {"expires_at": clock.text(held["expires_at"])}, "products": began.get("products")})
        await self.go_back_in(session)
        return session

    async def go_back_in(self, session: Session) -> None:
        sid = session.session_id

        async def go_on(session: Session, services: Services) -> str:
            if self.store.info(sid).get("from_files"):
                self.registry.load_files(sid)
            if self.store.event(sid, "session-started") is None:  # it died while it was reading the brief
                return await self._open(session, services)
            return "; ".join(await self.triggers.beat(sid))

        self.opening[sid] = self._spawn(self._begin(session, go_on), sid, "restart")
        self._watch(sid)

    def end_session(self, session_id: str, why: str) -> None:
        """The run is over: its token goes, whatever else happens. We go too, unless another run has begun meanwhile."""
        held = self.door_key.load() if self.door_key else None
        if self.door_key and (held is None or held["session_id"] == session_id):
            self.door_key.delete()
        self.gate.services.pop(session_id, None)
        self._over.add(session_id)
        if set(self.opening) - self._over - self._no_world:
            return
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
