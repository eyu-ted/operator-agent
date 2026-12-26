"""A whole operator for tests: real store, registry, gate, executor and triggers; a fake market and a scripted model."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from opagent.config import ROOT
from opagent.frontdoor import Event, FrontDoor, Session
from opagent.gate import Gate, Outcome
from opagent.models import Reply
from opagent.policy import Action
from opagent.registry import Registry
from opagent.services.fake import FakeServices
from opagent.session import Operator
from opagent.store import Store
from opagent.trace import Tracer

SID = "s1"
START = "2026-12-22T09:00:00Z"
LEADS = [{"lead_id": "p1", "company": "Kestrel Ledger", "size": 12, "stage": "new"},
         {"lead_id": "p2", "company": "Brightpath", "size": 40, "stage": "new"}]
PEOPLE = [{"person_id": "ruth", "lead_id": "p1", "name": "Ruth", "role": "CTO", "side": "prospect"},
          {"person_id": "omar", "lead_id": "p1", "name": "Omar", "role": "Engineering lead", "side": "prospect"},
          {"person_id": "daniel", "lead_id": "p2", "name": "Daniel", "role": "VP Engineering", "side": "prospect"},
          {"person_id": "noah", "lead_id": None, "name": "Noah", "role": "Owner", "side": "owner"}]


def day(n: float) -> str:
    """Virtual time n days after the session began."""
    from opagent import clock
    return clock.text((clock.seconds(START) or 0) + n * 86400)


def copy_registry(tmp: Path, change: Callable[[dict[str, Any]], None] | None = None) -> Path:
    """Our registry in a temporary folder, with the harness product changed. Templates count as approved there."""
    target = tmp / "reg" / "registry"
    shutil.copytree(ROOT / "registry", target)
    edit(target, "products/delivery-harness.yaml", lambda e: _ready(e, change))
    return target


def _ready(entry: dict[str, Any], change: Callable[[dict[str, Any]], None] | None) -> None:
    entry["evidence_base"]["path"] = str((ROOT / "../../delivery-harness").resolve())
    for t in entry["templates"]:
        t.update(status="approved", approved_by="owner", approved_at="test")
    if change:
        change(entry)


def edit(registry: Path, file: str, change: Callable[[Any], None]) -> None:
    path = registry / file
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


class Scripted:
    """Answers with what the test planned: a list of answers, or a function of (agent and trigger, the prompt)."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    async def chat(self, role: str, messages: Any, **kw: Any) -> Reply:
        text = "\n".join(m["content"] for m in messages) if isinstance(messages, list) else messages
        self.calls.append({"role": role, "text": text, "system": kw.get("system"), "purpose": kw.get("purpose")})
        answer = self.answers.pop(0) if self.answers else say()
        if callable(answer):
            self.answers.insert(0, answer)  # a function answers every call
            answer = answer(kw.get("purpose") or "", text)
        if isinstance(answer, Exception):
            raise answer
        return Reply(text=json.dumps(answer), data=answer, model="scripted", endpoint="test", tokens_in=len(text) // 4,
                     tokens_out=50, cost_usd=0.001, billed_usd=None, latency_s=0.0)


def say(*actions: tuple[str, dict[str, Any]], done: bool = True, why: str = "test") -> dict[str, Any]:
    return {"why": why, "actions": [{"tool": t, "args": a} for t, a in actions], "done": done}


def reply(body: str, subject: str = "Re: your question", **more: Any) -> tuple[str, dict[str, Any]]:
    return "send_message", {"subject": subject, "body": body, **more}


async def _nothing_to_ask(sid: str) -> list[str]:
    return []


class Desk:
    def __init__(self, tmp: Path, *answers: Any, registry: Path | None = None, world: FakeServices | None = None,
                 db: str = "s.sqlite3", answer_within: float = 30.0, ask_templates: bool = False) -> None:
        self.tmp = tmp
        self.store = Store(tmp / db)
        self.registry = Registry(self.store, registry or ROOT / "registry")
        self.world = world or FakeServices()
        if not self.world.state["leads"]:
            self.world.state.update(leads=[dict(x) for x in LEADS], people=[dict(p) for p in PEOPLE])
        self.model = Scripted(*answers)
        tracer = Tracer(self.store, tmp / "traces")
        self.gate = Gate(self.store, self.registry, tracer, wait_s=0.0)
        self.op = Operator(self.store, self.registry, tracer, self.model, self._connect, gate=self.gate,
                           answer_within=answer_within)
        if not ask_templates:  # the question about proposed templates has its own tests; the others count only what they ask for themselves
            self.op.triggers._templates = _nothing_to_ask  # type: ignore[method-assign]
        self.front = FrontDoor(self.store, self.op, log_path=tmp / "front.jsonl")
        self.pipeline, self.memory = self.gate.pipeline, self.gate.memory
        self.session = Session(SID, SID, "brief", {}, START, "Test", [], {})
        self.front.sessions[SID] = self.session

    async def _connect(self, session: Session) -> FakeServices:
        return self.world

    async def open(self, product: str | None = "delivery-harness") -> Desk:
        self.store.open_session(SID, SID)
        quiet, self.model.answers = self.model.answers, []  # the lead agent has nothing to say in most tests
        await self.op.start_session(self.session)
        self.model.answers, self.model.calls = quiet, []
        if product:
            for lead in LEADS:
                self.pipeline.set(SID, lead["lead_id"], product_id=product)
        return self

    def at(self, days: float) -> None:
        from opagent import clock
        self.store.set_clock(SID, clock.seconds(day(days)) or 0)

    async def event(self, event_id: str, kind: str, payload: dict[str, Any], at: float) -> tuple[str, str]:
        return await self.op.on_event(self.session, Event(event_id, kind, day(at), payload, {}, SID))

    async def mail(self, event_id: str, person: str, body: str, at: float = 1, subject: str = "Hello") -> tuple[str, str]:
        lead = next((p["lead_id"] for p in PEOPLE if p["person_id"] == person), "p1")
        return await self.event(event_id, "mail.received", {"from_person": person, "lead_id": lead, "subject": subject,
                                                            "body": body}, at)

    async def stop(self) -> None:
        self.store.stop(SID, "test")
        await self.op.on_stop(SID, "test")

    def send(self, person: str = "ruth", purpose: str = "first", body: str = "Would a call on Tuesday work?", *,
             trigger: str = "t1", source: str = "agent:outreach", agent: str | None = "outreach", **more: Any) -> Action:
        lead = next((p["lead_id"] for p in PEOPLE if p["person_id"] == person), None)
        args = more.pop("args", {"subject": "Hello", "body": body})
        return Action("send_message", SID, source, trigger=trigger, lead_id=lead, person_id=person,
                      product_id=more.pop("product", "delivery-harness"), agent=agent, purpose=purpose, args=args, **more)

    async def template(self, person: str = "ruth", purpose: str = "first", trigger: str = "t1") -> Outcome:
        """A message from an approved template: goes out without a yes."""
        args = {"template_id": "first-note", "slots": {"first_name": person.title(), "why_them": "Your team keeps a long backlog."}} \
            if purpose == "first" else {"template_id": "gentle-follow-up", "slots": {"first_name": person.title(),
                                                                                    "one_line": "Did you see my note?"}}
        return await self.gate.perform(self.send(person, purpose, trigger=trigger, args=args))

    def sent(self) -> list[dict[str, Any]]:
        return self.world.done("send_message")

    def traces(self) -> list[dict[str, Any]]:
        return [json.loads(line) for p in sorted((self.tmp / "traces").rglob("*.jsonl"))
                for line in p.read_text(encoding="utf-8").splitlines()]
