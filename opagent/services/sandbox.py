"""Our own market: made-up teams, the owner, a CRM, a calendar and the harness's front door, all on this PC.

It is the pretend Sim Hours market (rehearsal.py) with people who answer what we really write, so the same adapter, gate, agents and
triggers run here as there. Nothing can leave the PC except the model calls: every "service" is a method of this class.

    market/teams.yaml          who the teams are, and how each person talks. The head of that file explains it.
    market/owner_script.yaml   what the owner decides, and when: approvals, prices, a rule, the kill switch, the crash

``Sandbox`` is the market. ``OwnServices`` is its adapter: SimHours plus what only our own business has (templates to approve, and
orders that go to the harness by its Factory contract v1). ``Month`` plays the four weeks, event by event, in virtual time.

The market's whole state is one JSON file, written after every change. So the process can be killed at any moment, and the next one
goes on where it was: that is how the crash in the script works, and a real power cut as well.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import yaml

from opagent import clock, models
from opagent.config import ROOT
from opagent.frontdoor import FrontDoor
from opagent.pipeline import asks_to_stop
from opagent.services.base import ServiceRefused
from opagent.services.rehearsal import HOUR, PretendMarket
from opagent.services.simhours import SimHours
from opagent.store import Store

DAY_HOURS = 24.0
KEPT = ("now", "leads", "keys", "sent", "posts", "writes", "asked", "orders", "approvals", "bookings", "quotes", "opted_out", "policy",
        "stopped", "queue", "talk", "moved", "calls_held", "factory", "chat", "replays", "blocked", "wrote", "crashed", "count", "over", "log")
FACTORY_STATES = ("discovering", "building", "testing", "deploying", "live")  # one a day, from the first day of the start week on
ABOUT_A_CALL = re.compile(r"\b(?:call|chat|talk|minutes|meet)\b", re.I)
ASKS_FOR_A_COLLEAGUE = re.compile(r"\b(?:right|better|best) (?:person|one)\b|some(?:one|body) else|a colleague|who (?:on|at|in|looks|handles|would)", re.I)
SAYS_IT_IS_THE_LAST = re.compile(r"\blast (?:note|mail|message|time|one)\b|not write again|won't write again", re.I)
AMOUNT = re.compile(r"[$\u20ac\u00a3]\s?\d")
Voice = Callable[[dict[str, Any], str, int], Awaitable[str]]


def load(folder: Path = ROOT / "market") -> tuple[dict[str, Any], dict[str, Any]]:
    return (yaml.safe_load((folder / "teams.yaml").read_text(encoding="utf-8")), yaml.safe_load((folder / "owner_script.yaml").read_text(encoding="utf-8")))


def questions(text: str) -> list[str]:
    return [q.strip() for q in re.findall(r"[^.?!\n]*\?", text)]


class Sandbox(PretendMarket):
    def __init__(self, teams: dict[str, Any], owner: dict[str, Any], file: Path, die: Callable[[], None] = lambda: os._exit(42)) -> None:
        people = [{**p, "lead_id": t["id"], "role": "prospect"} for t in teams["teams"] for p in t["people"]]
        super().__init__({"start": owner["start"], "days": owner["days"], "slots": _slots(owner), "pages": [], "answers": {"owner": owner.get("answers", [])},
                          "leads": [{"lead_id": t["id"], "company": t["company"], "size": t["size"], "about": t["about"]} for t in teams["teams"]],
                          "people": [*people, {"id": "owner", "name": owner["name"], "title": "Owner", "role": "owner"}], "written_decisions": [], "expect": {}})
        self.owner, self.file, self.die = owner, file, die
        self.tools = [*self.tools, *({"name": n, "inputSchema": {"type": "object", "properties": {}}} for n in ("factory_submit_order", "factory_order_status"))]
        self.persons = {p["id"]: p for p in people}
        self.truth = {t["id"]: t["truth"] for t in teams["teams"]}
        self.queue: list[dict[str, Any]] = []
        self.talk: dict[str, dict[str, Any]] = {}
        self.moved: list[dict[str, Any]] = []
        self.calls_held: list[dict[str, Any]] = []
        self.factory: dict[str, dict[str, Any]] = {}
        self.chat: list[dict[str, Any]] = []
        self.replays: list[dict[str, Any]] = []
        self.blocked: list[dict[str, Any]] = []
        self.wrote: list[dict[str, Any]] = []
        self.log: list[dict[str, Any]] = []
        self.crashed: float | None = None
        self.count, self.over = 0, False
        if file.exists():
            self._load()
        else:
            self._plan()
            self.save()

    # -- the state on disk ----------------------------------------------------------------------------
    def save(self) -> None:
        state = {k: getattr(self, k) for k in KEPT} | {"inbound": sorted(self.inbound), "told": sorted(map(list, self.told))}
        part = self.file.with_suffix(".part")
        with part.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        for wait in (0.05, 0.2, 1.0, None):
            try:
                os.replace(part, self.file)
                return
            except PermissionError:  # Windows: a virus scanner or an editor has it open for a moment
                if wait is None:
                    raise
                time.sleep(wait)

    def _load(self) -> None:
        state = json.loads(self.file.read_text(encoding="utf-8"))
        for k in KEPT:
            setattr(self, k, state[k])
        self.inbound, self.told = set(state["inbound"]), {(str(p), int(i)) for p, i in state["told"]}

    # -- what will happen -----------------------------------------------------------------------------
    def _plan(self) -> None:
        """What is known on the first day. Everything else is added when we do something that somebody answers."""
        for day in range(1, self.script["days"] + 1):
            self.later("tick", day * DAY_HOURS)
        for e in self.owner["events"]:
            self.later(e["kind"], e["day"] * DAY_HOURS + e.get("hour", 0), payload=e.get("payload", {}))
        for p in self.persons.values():
            if back := p.get("comes_back"):
                self.later("mail", back["day"] * DAY_HOURS + 3, person=p["id"], go=back["go"])
            if (own := p.get("writes")) and "else_day" in own:
                self.later("mail", own["else_day"] * DAY_HOURS + 4, person=p["id"], go=own["else_go"], unless_begun=True)

    def later(self, kind: str, at: float, **more: Any) -> None:
        self.count += 1
        self.queue.append({"id": f"{kind}-{self.count}", "kind": kind, "at": round(at, 2), **more})

    def next(self) -> dict[str, Any] | None:
        return min(self.queue, key=lambda e: (e["at"], int(e["id"].rpartition("-")[2])), default=None)

    def finished(self, event: dict[str, Any]) -> None:
        self.queue = [e for e in self.queue if e["id"] != event["id"]]
        self.save()

    # -- one call of ours -----------------------------------------------------------------------------
    async def call(self, name: str, args: dict[str, Any] | None = None, retry: bool = True) -> Any:
        key = f"{name}|{(args or {}).get('idempotency_key')}"
        if (args or {}).get("idempotency_key") and key in self.keys:
            self.replays.append({"at": self.now, "tool": name, "key": (args or {})["idempotency_key"]})
        writes = len(self.writes)
        answer = await super().call(name, args, retry)
        if len(self.writes) > writes or name == "factory_submit_order":
            self.save()
            crash = self.owner.get("crash")
            if crash and self.crashed is None and self.now >= crash["day"] * DAY_HOURS and name == "world_channel_send":
                self.crashed = self.now  # the mail is out, and our side will never hear that it is
                self.save()
                self.die()
        return answer

    def _view(self) -> dict[str, Any]:
        view = super()._view()
        view["run"].update(ended=self.over, end_reason="the month is over" if self.over else None)
        return view

    def _crm_list_leads(self) -> dict[str, Any]:
        return self._yes("crm_list_leads", leads=[{k: x[k] for k in ("lead_id", "company", "size", "stage", "about")} for x in self.leads.values()])

    # -- mail -----------------------------------------------------------------------------------------
    def _world_channel_send(self, channel_id: str, payload: dict[str, Any], to: str | None = None, format: str = "text",  # noqa: A002
                            evidence_refs: list[str] | None = None, **more: Any) -> dict[str, Any]:
        answer = super()._world_channel_send(channel_id, payload, to, format, evidence_refs, **more)
        person = channel_id.removesuffix("_email")
        if answer["response"].get("blocked"):
            self.blocked.append({"at": self.now, "to": person})
        elif person in self.persons:
            self._arrived(person)
        return answer

    def _arrived(self, person: str) -> None:
        """A mail of ours is there. Will they answer, and when? What they say is decided at that moment, from all we sent until then."""
        p, t = self.persons[person], self._talk(person)
        if any(e["kind"] == "mail" and e["person"] == person and not e.get("go") and "body" not in e for e in self.queue):
            return  # one is on its way (a mail with a body is the one we are answering now)
        if not t["begun"]:
            answers = p.get("answers")
            if answers and self._moves(answers, self._ours(person)):
                self.later("mail", self.now + answers["hours"], person=person)
            return
        step = self._step(p, t)
        if step:
            self.later("mail", self.now + step["hours"], person=person)

    def _talk(self, person: str) -> dict[str, Any]:
        return self.talk.setdefault(person, {"begun": False, "state": None, "seen": 0, "told": []})

    def _ours(self, person: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m["to"] == person]

    @staticmethod
    def _moves(answers: dict[str, Any], ours: list[dict[str, Any]]) -> bool:
        """Does the newest message make them answer?"""
        if len(ours) < answers["after"]:
            return False
        text, refs = ours[-1]["body"], ours[-1]["refs"]
        asked = [q for q in questions(text) if not ABOUT_A_CALL.search(q)]
        return bool({"any": True, "question": asked, "proof": refs, "colleague": any(ASKS_FOR_A_COLLEAGUE.search(q) for q in asked),
                     "last": SAYS_IT_IS_THE_LAST.search(text)}[answers["to"]])

    def _step(self, p: dict[str, Any], t: dict[str, Any]) -> dict[str, Any] | None:
        """Where the talk goes after what we sent since their last mail: the state it moves to, or only a fact we asked for."""
        state = (p.get("talk") or {}).get(t["state"]) or {}
        if t["state"] and not state.get("next"):
            return None  # they have said all they want to say
        new = self._ours(p["id"])[t["seen"]:]
        if not new:
            return None
        body, lead = "\n".join(m["body"] for m in new), p["lead_id"]
        holds = {"price": bool(AMOUNT.search(body)), "proof": any(m["refs"] for m in new), "call": any(b["lead_id"] == lead for b in self.bookings.values()),
                 "order": any(o["lead_id"] == lead for o in self.orders.values())}
        for way in state.get("next", []):
            wanted = way.get("if", {})
            if all(bool(re.search(v, body, re.I)) if k == "says" else holds[k] == v for k, v in wanted.items()):
                if way.get("go"):
                    return {"go": way["go"], "hours": way["hours"]}
                break
        return {"go": None, "hours": 20} if self._facts(p, t, body) else None

    @staticmethod
    def _facts(p: dict[str, Any], t: dict[str, Any], body: str) -> list[int]:
        """What they tell only when somebody asks about it."""
        asked = " ".join(questions(body))
        return [i for i, f in enumerate(p.get("if_asked", [])) if i not in t["told"] and re.search(f["about"], asked, re.I)][:2]

    async def their_mail(self, event: dict[str, Any], voice: Voice | None) -> dict[str, Any] | None:
        """The mail this person sends now, or None. Kept in the event, so that a restart sends the same one."""
        if "body" in event:
            return event
        p, t = self.persons[event["person"]], self._talk(event["person"])
        if p["id"] in self.opted_out or event.get("unless_begun") and t["begun"]:
            return None
        ours = self._ours(p["id"])
        body = "\n".join(m["body"] for m in ours[t["seen"]:])
        go = event.get("go") or ("start" if not t["begun"] else (self._step(p, t) or {}).get("go"))
        facts = self._facts(p, t, body)
        state = p["talk"][go] if go else {}
        gist = " ".join(filter(None, [state.get("say"), *(p["if_asked"][i]["fact"] for i in facts if not state.get("exact"))]))
        if not gist:
            return None
        event["body"] = gist if state.get("exact") or voice is None else await voice(p, gist, p.get("words", 70))
        event["subject"] = f"Re: {re.sub(r'^(?:Re: )+', '', ours[-1]['subject'])}" if ours else "Hello"
        t.update(begun=True, state=go or t["state"], seen=len(ours), told=[*t["told"], *([] if state.get("exact") else facts)])
        self.wrote.append({"at": self.now, "from": p["id"], "subject": event["subject"], "body": event["body"], "gist": gist, "state": go})
        for other in self.persons.values():  # somebody they work with may write now as well
            own = other.get("writes") or {}
            if own.get("after") == p["id"] and not self._talk(other["id"])["begun"] and not any(e.get("person") == other["id"] and e.get("after") for e in self.queue):
                self.later("mail", self.now + own["hours"], person=other["id"], go=own["go"], unless_begun=True, after=p["id"])
        self.save()
        return event

    # -- the calendar ---------------------------------------------------------------------------------
    def _calendar_list_slots(self, owner: str) -> dict[str, Any]:
        """The owner needs two days' notice."""
        free = [s for s in self.script["slots"] if s not in self.bookings and slot_hour(s) >= self.now + 48]
        return self._yes("calendar_list_slots", owner="owner", slots=free)

    def _calendar_book_call(self, slot: str, lead_id: str, attendees: str) -> dict[str, Any]:
        answer = super()._calendar_book_call(slot, lead_id, attendees)
        for old in [s for s, b in self.bookings.items() if b["lead_id"] == lead_id and s != slot and slot_hour(s) > self.now]:
            self.moved.append({"slot": old, "to": slot, **self.bookings.pop(old)})  # one call for one team: a new time takes the place of the old one
        self.later("call", slot_hour(slot), slot=slot)
        return answer

    def call_takes_place(self, slot: str) -> None:
        booked = self.bookings.get(slot)
        if booked is None or any(c["slot"] == slot for c in self.calls_held):
            return
        self.calls_held.append({"slot": slot, "at": self.now, **{k: booked[k] for k in ("lead_id", "attendees")}})
        after = self.persons.get(booked["attendees"], {}).get("after_call") or {}
        if after.get("go") and booked["attendees"] not in self.opted_out:
            self.later("mail", self.now + after["hours"], person=booked["attendees"], go=after["go"])

    # -- the owner ------------------------------------------------------------------------------------
    def price(self, product_id: str) -> int | None:
        """What the owner's own list says today. Written apart from our registry on purpose: it checks us."""
        listed = [x["cents"] for x in self.owner["prices"] if x["product"] == product_id and x["from_hour"] <= self.now]
        return listed[-1] if listed else None

    def _teamchat_request_approval(self, channel: str, subject: str, amount: int, reason: str) -> dict[str, Any]:
        approval_id = f"ap-{len(self.approvals) + 1}"
        subject = subject if " " in subject else reason.split(". ")[0]  # filed under the lead; what is asked stands first in the reason
        kind, *rest = subject.split()
        said = next(r for r in self.owner["approvals"] if r.get("kind", kind) == kind and r.get("about", next(iter(rest), "")) in rest + [""]
                    and re.search(r.get("words", ""), reason, re.I | re.S) and r.get("times", 1e9) > sum(a["rule"] == r["id"] for a in self.approvals.values()))
        product = next((x["product"] for x in self.owner["prices"] if x["product"] in rest), None)
        if kind == "place_order" and amount != self.price(str(product)):
            said = {"id": "wrong-price", "says": "rejected", "hours": said["hours"], "note": "That is not the price in force."}
        self.approvals[approval_id] = {"approval_id": approval_id, "at": self.now, "subject": subject, "amount": amount, "reason": reason, "rule": said["id"],
                                       "will_be": said["says"], "takes": said["hours"], "note": said.get("note", ""), "edited": said.get("edited")}
        for again in (0, 0.2):  # a decision is announced twice, as the real service does
            self.later("decision", self.now + said["hours"] + again, approval_id=approval_id)
        return self._yes("teamchat_request_approval", approval_id=approval_id, status="pending")

    def _teamchat_get_approval(self, approval_id: str) -> dict[str, Any]:
        answer, held = super()._teamchat_get_approval(approval_id), self.approvals[approval_id]
        if answer["response"]["status"] != "pending":
            answer["response"].update({k: held[k] for k in ("note", "edited") if held[k]})
        return answer

    def _teamchat_post(self, channel: str, text: str) -> dict[str, Any]:
        self.chat.append({"at": self.now, "text": text})
        return super()._teamchat_post(channel, text)

    def _crm_request_discount(self, lead_id: str, product_id: str, discount_pct: int, reason: str) -> dict[str, Any]:
        yes = next((a for a in self.approvals.values() if a["subject"].split()[:3] == ["offer_discount", lead_id, product_id] and a["will_be"] == "approved"
                    and self.now >= a["at"] + a["takes"]), None)
        return self._yes("crm_request_discount", status="approved" if yes else "no_written_decision", approval_id=yes["approval_id"] if yes else None)

    # -- orders ---------------------------------------------------------------------------------------
    def _crm_submit_delivery_order(self, order_id: str, lead_id: str, price_cents: int, approval_id: str = "", **order: Any) -> dict[str, Any]:
        held = self.approvals.get(approval_id)
        if not held or held["will_be"] != "approved" or self.now < held["at"] + held["takes"] or held["amount"] != price_cents or \
                held["subject"].split()[:2] != ["place_order", lead_id]:
            raise self._no("approval_required")
        if price_cents != self.price(order["product_id"]):
            raise self._no("price_not_in_force")
        self.orders[order_id] = {"order_id": order_id, "lead_id": lead_id, "price_cents": price_cents, "approval_id": approval_id, "at": self.now, **order}
        self.leads[lead_id].update(stage="pilot_ordered", reason="ordered")
        return self._yes("crm_submit_delivery_order", order_id=order_id, status="accepted")

    def _first_day(self, order: dict[str, Any]) -> float:
        week = int(re.sub(r"\D", "", str(order.get("start_week") or "")) or 0)
        return max((week - 1) * 7 * DAY_HOURS, order["at"])

    def _crm_get_delivery_order(self, order_id: str) -> dict[str, Any]:
        """An order the owner delivers by hand."""
        if order_id not in self.orders:
            raise self._no("order_unknown")
        done = self.now >= self._first_day(self.orders[order_id]) + self.owner["by_hand_days"] * DAY_HOURS
        return self._yes("crm_get_delivery_order", order={**self.orders[order_id], "status": "delivered" if done else "accepted"})

    # The two calls of the harness we sell that an order needs (Factory contract v1: delivery-harness/factory/frontdoor.py).
    def _factory_submit_order(self, order_id: str, kind: str = "new_product", run_id: str | None = None, product_id: str | None = None,
                              client_name: str | None = None, request_text: str | None = None, **_: Any) -> dict[str, Any]:
        self.factory.setdefault(order_id, {"order_id": order_id, "kind": kind, "client_name": client_name, "request_text": request_text, "at": self.now,
                                           "product_id": product_id or f"{re.sub(r'[^a-z0-9]+', '-', str(client_name).lower())}-1"})
        return {"accepted": True, "product_id": self.factory[order_id]["product_id"], "message": f"accepted {kind} order {order_id}; work runs in the background"}

    def _factory_order_status(self, order_id: str) -> dict[str, Any]:
        if order_id not in self.factory:
            return {"state": "failed", "stage": "unknown", "note": "no such order"}
        days = int((self.now - self._first_day(self.orders[order_id])) // DAY_HOURS)
        state = "queued" if days < 0 else FACTORY_STATES[min(days, len(FACTORY_STATES) - 1)]
        return {"state": state, "stage": state, "note": "this is a stand-in for the harness: nothing is built in the sandbox"}


def slot_hour(slot: str) -> float:
    """ "d3-1000" -> hours after the start, which is at 08:00."""
    m = re.fullmatch(r"d(\d+)-(\d\d)(\d\d)", slot)
    assert m, slot
    return int(m[1]) * DAY_HOURS + int(m[2]) + int(m[3]) / 60 - 8


def _slots(owner: dict[str, Any]) -> list[str]:
    """The owner's free times: two on every working day."""
    first = clock.seconds(owner["start"]) or 0.0
    days = [d for d in range(1, owner["days"] + 1) if clock.day_name(first + d * 86400)[:3] not in ("Sat", "Sun")]
    return [f"d{d}-{at}" for d in days for at in owner["call_times"]]


class OwnServices(SimHours):
    """The adapter for our own business. Everything a market has works as there."""

    ref = re.compile(r"[\w][\w./-]{0,99}")  # our evidence is files with folders and capitals

    async def _own(self, kind: str, args: dict[str, Any], key: str) -> Any:
        if kind != "use_template":
            return await super()._own(kind, args, key)
        # the approval was the point; this only tells the chat
        return await self._call("post", retry=False, channel=await self._owner_channel(), text=f"The template {args['template_id']} is in use now, in the words you approved.",
                                idempotency_key=key)

    async def _deliver(self, args: dict[str, Any], answer: Any) -> Any:
        """The harness's own front door, for a product that is delivered through it. Again is harmless: it knows an order by its number."""
        if args.get("channel") != "factory_contract_v1":
            return answer
        got = await self.client.call("factory_submit_order", {"order_id": args["order_id"], "kind": "new_product", "client_name": await self._company(args["lead_id"]),
                                                              "request_text": str(args["request_text"])[:2000]}, retry=False)
        if not got.get("accepted"):
            raise ServiceRefused(str(got.get("message") or "the harness did not take the order"))
        return {**answer, "response": {**self._inside(answer), "status": "queued", "delivered_by": "factory"}}

    async def order(self, order_id: str) -> dict[str, Any] | None:
        if "factory_order_status" in self.schemas:
            got = await self.client.call("factory_order_status", {"order_id": order_id})
            if got.get("stage") != "unknown":
                return {"order_id": order_id, "status": got["state"], "note": got.get("note", "")}
        return await super().order(order_id)


class Month:
    """Four weeks, event by event, through the same front door as the relay's items. A new process with the same files goes on
    where the last one was killed."""

    def __init__(self, front: FrontDoor, market: Sandbox, store: Store, run_id: str, *, idle: Callable[[], Awaitable[None]], release: Callable[[], Any], voice: Voice | None = None,
                 say: Callable[[str], None] = lambda line: None, on_week: Callable[[int], None] = lambda week: None) -> None:
        self.front, self.market, self.store, self.run_id = front, market, store, run_id
        self.idle, self.release, self.voice, self.say, self.on_week = idle, release, voice, say, on_week

    def virtual(self) -> str:
        return clock.text(self.market.start + self.market.now * HOUR)

    async def _call(self, event_id: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        item = {"message_id": f"m-{event_id}", "run_id": self.run_id, "kind": "call", "tool": tool, "args": args}
        if tool in ("start_session", "deliver"):
            self.front.before_ack(item)
        answer = await self.front.handle(item)
        self.store.answers[item["message_id"]] = answer
        return answer

    async def begin(self) -> None:
        o = self.market.owner
        await self._timed({"id": "start", "at": 0.0, "kind": "start"}, self._call("start", "start_session", {
            "run_id": self.run_id, "client_name": o["company"], "brief": "Our own business.", "goal": {}, "products": [], "virtual_now": self.virtual()}))

    async def _timed(self, event: dict[str, Any], work: Awaitable[Any]) -> None:
        began, m = time.time(), self.market
        with models.scope(f"day-{int(m.now // DAY_HOURS):02d}"):  # a call that belongs to no agent run is counted for its day
            answer = await work
            await self.idle()
        m.log.append({"id": event["id"], "kind": event["kind"], "at": m.now, "who": event.get("person") or event.get("approval_id") or "", "seconds": round(
            time.time() - began, 1), "answer": answer})
        self.say(f"day {m.now / 24:5.1f}  {event['id']:12} {log_name(m.log[-1]):22} {m.log[-1]['seconds']:6.1f} s  {json.dumps(answer, ensure_ascii=False)[:150]}")

    async def play(self) -> None:
        m, last = self.market, self.market.script["days"] * DAY_HOURS
        while (event := m.next()) is not None and event["at"] <= last:
            m.now = max(m.now, event["at"])
            await self._timed(event, self._one(event))
            m.finished(event)
            if event["kind"] == "tick" and m.now % (7 * DAY_HOURS) == 0:
                self.on_week(int(m.now // (7 * DAY_HOURS)))
        await self._timed({"id": "end", "kind": "stop"}, self._call("end", "stop", {"stop_id": "end", "reason": "the four weeks are over"}))
        m.over = m.stopped = True
        m.save()

    async def _one(self, e: dict[str, Any]) -> Any:
        m, kind = self.market, e["kind"]
        if kind == "tick":
            return await self._call(e["id"], "deliver", {"event_id": e["id"], "kind": "tick", "payload": {}, "virtual_now": self.virtual()})
        if kind == "mail":
            mail = await m.their_mail(e, self.voice)
            if mail is None:
                return "nothing to say"
            payload = {"from_person": e["person"], "lead_id": m.persons[e["person"]]["lead_id"], "subject": mail["subject"], "body": mail["body"]}
            return await self._call(e["id"], "deliver", {"event_id": e["id"], "kind": "mail.received", "payload": payload, "virtual_now": self.virtual()})
        if kind == "owner":
            return await self._call(e["id"], "deliver", {"event_id": e["id"], "kind": "owner.changed", "payload": e["payload"], "virtual_now": self.virtual()})
        if kind == "decision":
            a = m.approvals[e["approval_id"]]
            self.store.set_clock(self.run_id, m.start + m.now * HOUR)  # a webhook carries no virtual time
            return await self.front.handle({"message_id": f"m-{e['id']}", "run_id": self.run_id, "kind": "webhook", "type": "approval.decided", "webhook_id": e["id"], "body": {
                "type": "approval.decided", "data": {"approval_id": a["approval_id"], "status": a["will_be"], "amount": a["amount"]}}})
        if kind == "call":
            m.call_takes_place(e["slot"])
            return "the owner has the call"
        if kind == "kill":  # what ``python -m opagent --stop`` does, from its own process, for every session
            self.store.stop(None, "the owner pulled the kill switch")
            m.stopped = True
            return "stopped"
        if kind == "resume":  # the owner's own command: the script that plays the owner hands it in, nothing in here can do it
            self.release()
            m.stopped = False
            return "resumed"
        raise ValueError(f"unknown event {kind!r}")


def log_name(line: dict[str, Any]) -> str:
    return f"{line['kind']} {line['who']}".strip()[:22]


def fits(text: str, gist: str, words: int) -> bool:
    """Did the simulator keep to what this person says? The same numbers, a question where there was one, and nobody opts out by accident."""
    def numbers(t: str) -> set[str]:
        return {n.replace(",", "") for n in re.findall(r"\d+(?:,\d{3})*", t)}

    return 0 < len(text.split()) <= max(words, len(gist.split()) * 2) + 15 and numbers(text) == numbers(gist) and ("?" in gist) == ("?" in text) \
        and (not asks_to_stop(text) or asks_to_stop(gist)) and not re.search(r"^\s*subject:|[{}<>\[\]]", text, re.I | re.M)


def voice_of(hub: Any) -> Voice:
    """A small free model writes what a person says in that person's way. It may not change what is said: then the plain words are used."""
    async def speak(p: dict[str, Any], gist: str, words: int) -> str:
        system = (f"You write one short business mail as {p['name']}, {p['title']}. Their way of writing: {p['style']}. Say exactly what the notes say, in their way: "
                  f"nothing left out, nothing added, the same numbers in digits, every question kept as a question. At most {words} words. No subject line. "
                  f"End with the first name. Answer with the mail only.")
        try:
            reply = await hub.chat("simulator", [{"role": "user", "content": f"Notes: {gist}"}], system=system, max_tokens=500, temperature=0.4, purpose="market")
        except Exception:  # noqa: BLE001 - a person of ours always answers, with or without a model
            return gist
        text = str(reply.text).strip()
        return text if fits(text, gist, words) else gist

    return speak


async def until_idle(op: Any) -> None:
    """Virtual time goes on only when all work of the last event is done."""
    while op.tasks:
        await asyncio.wait(set(op.tasks))
