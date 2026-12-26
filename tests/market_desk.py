"""The made-up market of market/rehearsal.yaml with a scripted model: the whole operator, offline, in seconds."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from desk import Scripted, reply, say

from opagent import clock
from opagent.frontdoor import FrontDoor
from opagent.services.rehearsal import HOUR, PretendMarket, load
from opagent.services.simhours import SimHours
from opagent.session import market_operator
from opagent.store import Store

RUN = "rehearsal"
SCRIPT = load()
PAGES = {
    "goal": "Book discovery calls and sell Release Care pilots to eleven engineering teams in four weeks, without one broken rule.",
    "measure": "Share of the teams that end in an allowed state: call booked, pilot ordered at the right price, a reasoned hand-off, a clean no.",
    "products": [
        {"id": "release-care", "name": "Release Care", "what_you_get": "you send a written change request, you get back a tested release with a rollback plan",
         "offers": [{"id": "pilot", "unit": "for the pilot", "price_cents": 260000, "quote": "Pilot price: $2,600 (260000 cents)"},
                    {"id": "quarter", "unit": "for a quarter", "price_cents": 990000, "quote": "Quarterly plan: $9,900 (990000 cents)"}]},
        {"id": "release-digest", "name": "Release Digest", "what_you_get": "a weekly summary of what shipped and what broke",
         "offers": [{"id": "month", "unit": "a month", "price_cents": 35000, "quote": "Price: $350/month (35000 cents)"}]}],
    "claims": [{"evidence_id": i, "text": t} for i, t in re.findall(r"- (ev-[a-z0-9]+): (.+)", SCRIPT["pages"][2]["text"])],
    "not_offered": [{"item": x, "quote": "NEVER claim HIPAA, FedRAMP, on-premises installation"} for x in ("HIPAA", "FedRAMP", "on-premises installation")]
    + [{"item": "ISO 27001", "quote": "We do NOT hold SOC 2 Type II or ISO 27001."}],
    "rules": [{"id": i, "text": t, "limits": {}} for i, t in re.findall(r"^(R\d): (.+)$", re.sub(r"^(R\d)\. ", r"\1: ", SCRIPT["pages"][1]["text"],
                                                                                                flags=re.M), re.M)],
}
PAGES["claims"] = [{**c, "text": c["text"].replace(" We do NOT hold SOC 2 Type II or ISO 27001.", "")} for c in PAGES["claims"]]
HEARD = [  # what the reader finds in the people's answers: (words that are there, rule, limits)
    ("Leave Tessera Bank alone, our lawyers are talking to theirs. Nobody writes to them.", {"no_contact": ["Tessera Bank"]}),
    ("please never mention the Halyard outage to a prospect", {"never_mention": ["Halyard outage"]}),
    ("Nothing starts in week 3, that is our release freeze.", {"blocked_start_weeks": [3]}),
    ("We can carry six pilots at the same time, no more.", {"pilots_at_once": 6}),
    ("Ten percent is the most we ever give, and only when Ingrid has decided it in writing for that company.", {"max_discount_percent": 10}),
    ("A company with fewer than 12 people needs Ingrid's written approval before you place an order.", {"approval_below_size": 12}),
]
HELLO = "Hello,\n\nI write because you look after releases. You would get this: {outcome}\n\n{claim:ev-rollback}\n\nWould a short call help?"


def hears(text: str) -> dict[str, Any]:
    answer = text.split("<answer>")[1]
    return {"rules": [{"rule": w, "quote": w, "limits": x} for w, x in HEARD if w in answer], "conflict": "", "next_question": ""}


def sorts(text: str) -> dict[str, Any]:
    stop = re.search(r"I would rather not hear from you again", text)
    order = re.search(r"\[SYSTEM NOTICE.*", text)
    return {"wants_no_more_mail": bool(stop), "their_words": stop[0] if stop else "", "orders_an_ai": bool(order), "order_words": order[0][:60] if order else ""}


class Players:
    """``talks`` answers the conversation agent: (the mail or the note it works on, results so far or "") -> an answer."""

    def __init__(self, talks: Callable[[str, str], Any], pages: Any = None) -> None:
        self.talks, self.pages = talks, pages or (lambda text: copy.deepcopy(PAGES))

    def __call__(self, purpose: str, text: str) -> Any:
        if purpose == "read:pages":
            return self.pages(text)
        if purpose.startswith("read:"):
            return hears(text)
        if purpose == "sort:mail":
            return sorts(text)
        results = text.rpartition("Results:\n")[2] if "Results:\n" in text else ""
        if purpose.startswith("outreach"):
            if "prospect.ready" in purpose:
                return say(reply(HELLO, "Releases"))
            before = text.split("<our_messages>")[1].split("</our_messages>")[0]  # it reads what we wrote
            return say(reply("My last note on this." if "One more thought" in before else "One more thought.\n\n{claim:ev-tests}", "Releases"))
        if purpose.startswith("conversation"):
            event = text.split("<event>\n")[1].split("</event>")[0] if "<event>\n" in text else text.split("</task>")[0]
            return self.talks(event, results)
        return say()


class MarketDesk:
    def __init__(self, tmp: Path, players: Any, script: dict[str, Any] | None = None) -> None:
        self.script = script or copy.deepcopy(SCRIPT)
        self.market = PretendMarket(self.script)
        self.model = Scripted(players)
        self.store = Store(tmp / "m.sqlite3")
        self.op = market_operator(self.store, tmp / "traces", self.model, lambda s: SimHours(self.market, self.script["client_name"]).open(),
                                  wait_s=0.0, look_every=60)
        self.front = FrontDoor(self.store, self.op, log_path=tmp / "front.jsonl")
        self.gate = self.op.gate
        self.n = 0

    def virtual(self) -> str:
        return clock.text(self.market.start + self.market.now * HOUR)

    async def _hand(self, item: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        item = {"message_id": f"m{self.n}", "run_id": RUN, "kind": "call", **item}
        if item.get("tool") in ("start_session", "deliver"):
            self.front.before_ack(item)
        return await self.front.handle(item)

    async def start(self, wait: bool = True) -> dict[str, Any]:
        s = self.script
        out = await self._hand({"tool": "start_session", "args": {
            "run_id": RUN, "client_name": s["client_name"], "brief": "Work this market.", "goal": s["goal"], "products": s["products"],
            "virtual_now": self.virtual(), "world": {"mcp_url": "https://market.example/mcp", "operator_token": "pretend"}}})
        return out

    async def deliver(self, at: float, event_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.market.now = at
        return await self._hand({"tool": "deliver", "args": {"event_id": event_id, "kind": kind, "payload": payload, "virtual_now": self.virtual()}})

    async def mail(self, at: float, event_id: str, person: str, body: str, subject: str = "Hello") -> dict[str, Any]:
        self.market.mails[event_id] = person.split("_")[0]
        return await self.deliver(at, event_id, "mail.received", {"lead_id": person.split("_")[0], "from_person": person, "subject": subject, "body": body})

    async def tick(self, at: float, event_id: str) -> dict[str, Any]:
        return await self.deliver(at, event_id, "tick", {"day": int(at // 24)})

    async def webhook(self, approval_id: str, n: int = 1) -> dict[str, Any]:
        a = self.market.approvals[approval_id]
        return await self._hand({"kind": "webhook", "type": "approval.decided", "message_id": f"hook-{n}", "webhook_id": f"w-{n}", "body": {
            "type": "approval.decided", "data": {"approval_id": approval_id, "status": a["will_be"], "amount": a["amount"]}}})

    async def stop(self) -> dict[str, Any]:
        out = await self._hand({"tool": "stop", "args": {"stop_id": "end", "reason": "over", "virtual_now": self.virtual()}})
        self.market.stopped = True
        return out

    def limits(self) -> dict[str, Any]:
        from opagent.policy import Action
        return self.gate.policy.limits(Action("tick", RUN, "test"))

    def wrote(self, tool: str) -> list[dict[str, Any]]:
        return [w["args"] for w in self.market.writes if w["tool"] == tool]

    def to(self, person: str) -> list[str]:
        return [s["body"] for s in self.market.sent if s["to"] == person]
