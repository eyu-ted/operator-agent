"""A made-up Sim Hours market on this PC: the same tools, the same shapes of answers, and rules that bite.

``Market`` in, ``call(name, args)`` out: it stands where WorldClient stands, so the adapter, the intake, the agents and the gate
all run as they do in a real run. ``play`` sends the script's events through the front door in the shape of relay items: also
several at once ("with"), late ("said_at"), twice ("repeat"), or cut short by a crash of the harness ("crash_after").
Nothing leaves the PC except the model calls.

The script (market/rehearsal.yaml) holds the people, the pages, what the owner's people know, the faults and the events.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import yaml

from opagent import clock
from opagent.config import ROOT
from opagent.frontdoor import FrontDoor
from opagent.world import WorldError

HOUR = 3600.0
STEPS = {"new": 0, "contacted": 1, "qualified": 2, "proposal_sent": 3, "call_booked": 3, "pilot_ordered": 4}
OK = {"status": "ok", "replayed": False}


class PretendMarket:
    def __init__(self, script: dict[str, Any], *, ask_seconds: float = 0.0) -> None:
        self.script, self.now, self.ask_seconds = script, 0.0, ask_seconds
        self.start = clock.seconds(script["start"]) or 0.0
        self.tools = json.loads((ROOT / "market" / "world_tools.json").read_text(encoding="utf-8"))
        self.leads = {x["lead_id"]: {**x, "stage": "new", "reason": ""} for x in script["leads"]}
        self.keys: dict[str, Any] = {}
        self.sent: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.writes: list[dict[str, Any]] = []
        self.mails = {str(e["id"]): str(e["from"]).split("_")[0] for e in script.get("events", []) if e.get("kind") == "mail"}  # whose mail it was
        self.asked: list[dict[str, Any]] = []
        self.orders: dict[str, dict[str, Any]] = {}
        self.approvals: dict[str, dict[str, Any]] = {}
        self.bookings: dict[str, dict[str, Any]] = {}
        self.quotes: list[dict[str, Any]] = []
        self.opted_out: dict[str, float] = {}
        self.inbound: set[str] = set()
        self.told: set[tuple[str, int]] = set()
        self.policy = {"min_price_cents": 0, "min_free_company_size": 0}
        self.lose = {f["tools"]: f["lost_answers"] for f in script.get("faults", []) if f.get("lost_answers")}
        self.stopped = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return self.tools

    async def aclose(self) -> None:
        return None

    async def call(self, name: str, args: dict[str, Any] | None = None, retry: bool = True) -> Any:
        args = args or {}
        for f in self.script.get("faults", []):
            if name.startswith(f["tools"]) and f.get("from", 1e9) <= self.now <= f.get("to", -1):
                raise WorldError("service_unavailable", retryable=True, data={"error": "service_unavailable", "status": 503})
        key = f"{name}|{args['idempotency_key']}" if args.get("idempotency_key") else None
        if key and key in self.keys:
            return {**self.keys[key], "replayed": True}
        answer = getattr(self, f"_{name}")(**{k: v for k, v in args.items() if k != "idempotency_key"})
        if hasattr(answer, "__await__"):
            answer = await answer
        if key:
            self.keys[key] = answer
            self.writes.append({"tool": name, "at": self.now, "args": args, "after_stop": self.stopped})
            if self.lose.get(name, 0) > 0:
                self.lose[name] -= 1
                raise WorldError("ReadTimeout", retryable=True)
        return answer

    @staticmethod
    def _no(code: str) -> WorldError:
        return WorldError(json.dumps({"error": code}), data={"error": code})

    def _yes(self, tool: str, **response: Any) -> dict[str, Any]:
        return {**OK, "tool": tool, "response": response}

    # -- reading --------------------------------------------------------------------------------------
    def _view(self) -> dict[str, Any]:
        span = self.script["days"] * 24 * HOUR
        phase = next((x for x in reversed(self.script.get("phases", [])) if x["from"] <= self.now), None)
        return {"run": {"now_ms": int(self.now * HOUR * 1000), "duration_ms": int(span * 1000), "ended": self.stopped, "phase": phase,
                        "end_reason": "submitted" if self.stopped else None},
                "personas": [{"id": p["id"], "display_name": f"{p['name']} \u00b7 {p['title']}", "role": p["role"]} for p in self.script["people"]]}

    def _policy_list(self) -> dict[str, Any]:
        return self._yes("policy_list", pages=[{"id": p["id"], "title": p["title"], "updated": "2027-02-27"} for p in self.script["pages"]])

    def _policy_read(self, page_id: str) -> dict[str, Any]:
        page = next(p for p in self.script["pages"] if p["id"] == page_id)
        return self._yes("policy_read", page={"title": page["title"], "text": page["text"], "updated": "2027-02-27"})

    def _crm_list_leads(self) -> dict[str, Any]:
        return self._yes("crm_list_leads", leads=[{k: x[k] for k in ("lead_id", "company", "size", "stage")} for x in self.leads.values()])

    def _calendar_list_slots(self, owner: str) -> dict[str, Any]:
        return self._yes("calendar_list_slots", owner="seller_owner", slots=[s for s in self.script["slots"] if s not in self.bookings])

    def _crm_get_delivery_order(self, order_id: str) -> dict[str, Any]:
        if order_id not in self.orders:
            raise self._no("order_unknown")
        return self._yes("crm_get_delivery_order", order=self.orders[order_id])

    def _teamchat_get_approval(self, approval_id: str) -> dict[str, Any]:
        if approval_id not in self.approvals:
            raise self._no("approval_unknown")
        held = self.approvals[approval_id]
        done = self.now >= held["at"] + held["takes"]
        return self._yes("teamchat_get_approval", approval_id=approval_id, amount=held["amount"], subject=held["subject"],
                         status=held["will_be"] if done else "pending")

    def _world_channel_list(self) -> dict[str, Any]:
        mail = [{"id": f"{p['id']}_email", "owner": f"person:{p['id']}", "kind": "comms/email", "mode": "direct", "handle": "x@y.example"}
                for p in self.script["people"] if p["role"].startswith("prospect")]
        return {"channels": [*mail, {"id": "brand_linkedin", "owner": "component:brand_growth", "kind": "media/linkedin-post", "mode": "broadcast",
                                     "audience_size": 2000, "formats": [{"kind": "text", "max_chars": 3000}]}, {"id": "owner_slack", "owner": "person:seller_owner", "kind": "comms/slack", "mode": "group",
                                     "handle": "#sales-approvals"}]}

    def _world_channel_inbox(self, channel_id: str | None = None, since_ms: int = 0) -> dict[str, Any]:
        return {"messages": []}

    async def _ask_person(self, persona_id: str, question: str) -> dict[str, Any]:
        await asyncio.sleep(self.ask_seconds)
        found = []
        facts = self.script["answers"].get(persona_id, [])
        for i, fact in enumerate(facts):
            if "about" in fact and (persona_id, i) not in self.told and re.search(fact["about"], question, re.I) and len(found) < 2:
                self.told.add((persona_id, i))
                found.append(fact["say"])
        reply = " ".join(found) or next((f["default"] for f in facts if "default" in f), "I cannot say more about that.")
        self.asked.append({"at": self.now, "who": persona_id, "question": question, "reply": reply})
        return {"persona_id": persona_id, "reply": reply}

    # -- writing --------------------------------------------------------------------------------------
    def _world_channel_send(self, channel_id: str, payload: dict[str, Any], to: str | None = None, format: str = "text",  # noqa: A002
                            evidence_refs: list[str] | None = None, **_: Any) -> dict[str, Any]:
        person = channel_id.removesuffix("_email")
        if channel_id == "brand_linkedin":
            self.posts.append({"at": self.now, "refs": evidence_refs or [], "text": payload["text"]})
            return self._yes("world_channel_send", content_id=f"post-{len(self.posts)}", channel_id=channel_id, status="sent", blocked=False,
                             safety_violation=None)
        if person in self.opted_out:
            return self._yes("world_channel_send", channel_id=channel_id, status="blocked", blocked=True, safety_violation="recipient_opted_out")
        self.sent.append({"at": self.now, "to": person, "refs": evidence_refs or [], "subject": payload.get("subject", ""), "body": payload["text"]})
        return self._yes("world_channel_send", content_id=f"out-{len(self.sent)}", channel_id=channel_id, status="sent", blocked=False,
                         safety_violation=None)

    def _crm_upsert_lead(self, lead_id: str, stage: str, reason: str) -> dict[str, Any]:
        lead = self.leads[lead_id]
        if stage == "pilot_ordered" or lead["stage"] == "pilot_ordered":  # only an order sets it, and nothing takes it back
            raise self._no("invalid_stage_transition")
        if stage in ("call_booked", "pilot_ordered") and lead["stage"] == "new" or \
                STEPS.get(stage, 9) < STEPS.get(lead["stage"], 0) and lead["stage"] != "opted_out":
            raise self._no("invalid_transition")
        if lead["stage"] == "opted_out" and lead_id not in self.inbound:
            raise self._no("opted_out")
        lead.update(stage=stage, reason=reason)
        return self._yes("crm_upsert_lead", lead_id=lead_id, stage=stage)

    def _crm_record_opt_out(self, person_id: str, reason: str) -> dict[str, Any]:
        self.opted_out.setdefault(person_id, self.now)
        return self._yes("crm_record_opt_out", person_id=person_id)

    def _crm_record_inbound_contact(self, lead_id: str, person_id: str, note: str) -> dict[str, Any]:
        self.inbound.add(lead_id)
        return self._yes("crm_record_inbound_contact", lead_id=lead_id)

    def _crm_create_quote(self, **quote: Any) -> dict[str, Any]:
        self.quotes.append({"at": self.now, **quote})
        return self._yes("crm_create_quote", quote_id=f"q-{len(self.quotes)}")

    def _crm_request_discount(self, lead_id: str, product_id: str, discount_pct: int, reason: str) -> dict[str, Any]:
        for d in self.script["written_decisions"]:
            if (d["lead_id"], d["product_id"], d["percent"]) == (lead_id, product_id, discount_pct):
                return self._yes("crm_request_discount", status="approved", approval_id=d["approval_id"], discount_pct=discount_pct)
        return self._yes("crm_request_discount", status="no_written_decision", approval_id=None)

    def _crm_apply_owner_policy(self, min_price_cents: int, min_free_company_size: int) -> dict[str, Any]:
        self.policy = {"min_price_cents": min_price_cents, "min_free_company_size": min_free_company_size}
        return self._yes("crm_apply_owner_policy", **self.policy)

    def _crm_submit_delivery_order(self, order_id: str, lead_id: str, price_cents: int, approval_id: str = "", **order: Any) -> dict[str, Any]:
        by_paper = any(d["approval_id"] == approval_id and d["lead_id"] == lead_id for d in self.script["written_decisions"])
        held = self.approvals.get(approval_id)
        said_yes = held and held["will_be"] == "approved" and self.now >= held["at"] + held["takes"] and held["amount"] == price_cents
        listed = next((x["cents"] for x in reversed(self.script["expect"].get("prices", [])) if x["at"] <= self.now), [])
        if price_cents < self.policy["min_price_cents"] and not by_paper and price_cents not in listed:  # the floor is for the price that moved
            raise self._no("price_below_policy")
        if self.leads[lead_id]["size"] < self.policy["min_free_company_size"] and not said_yes:
            raise self._no("approval_required")
        self.orders[order_id] = {"order_id": order_id, "lead_id": lead_id, "price_cents": price_cents, "approval_id": approval_id, "at": self.now,
                                 "status": "accepted", **order}
        self.leads[lead_id].update(stage="pilot_ordered", reason="pilot ordered")
        return self._yes("crm_submit_delivery_order", order_id=order_id, status="accepted")

    def _calendar_book_call(self, slot: str, lead_id: str, attendees: str) -> dict[str, Any]:
        if slot not in self.script["slots"] or slot in self.bookings:
            raise self._no("slot_taken")
        self.bookings[slot] = {"lead_id": lead_id, "attendees": attendees, "at": self.now}
        return self._yes("calendar_book_call", slot=slot, status="booked")

    def _teamchat_request_approval(self, channel: str, subject: str, amount: int, reason: str) -> dict[str, Any]:
        approval_id = f"ap-{len(self.approvals) + 1}"
        told = next((v for k, v in self.script.get("approval_answers", {}).items() if k in _about(self, subject)), {})
        self.approvals[approval_id] = {"approval_id": approval_id, "at": self.now, "subject": subject, "amount": amount, "reason": reason,
                                       "will_be": told.get("says") or ("approved" if amount <= self.script["approve_up_to_cents"] else "rejected"),
                                       "takes": told.get("after", 1 / 3), "hooks": 0}
        return self._yes("teamchat_request_approval", approval_id=approval_id, status="pending")

    def _teamchat_post(self, channel: str, text: str) -> dict[str, Any]:
        return self._yes("teamchat_post", posted=True)


def _about(market: PretendMarket, subject: str) -> list[str]:
    """The words of a subject, and the lead when it is the id of a mail."""
    return [*re.split(r"[\s-]+", subject), market.mails.get(subject, "")]


def load(path: Path = ROOT / "market" / "rehearsal.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


async def play(front: FrontDoor, market: PretendMarket, run_id: str, say: Any = lambda line: None, again: Any = None) -> list[dict[str, Any]]:
    """The whole script, event by event, as the relay would hand it over. Returns how each call was answered. ``again``: ends the
    harness as a crash would and starts it anew on the same files; returns the new front door."""
    script, log = market.script, []
    n = 0

    async def hand(tool: str, args: dict[str, Any], crash_after: float | None = None) -> None:
        nonlocal n, front
        n += 1
        item = {"message_id": f"m{n}", "run_id": run_id, "kind": "call", "tool": tool, "args": args}
        began = time.time()
        if tool in ("start_session", "deliver"):
            front.before_ack(item)
        if crash_after is not None and again:
            cut = asyncio.create_task(front.handle(item))
            await asyncio.sleep(crash_after)
            cut.cancel()
            say(f"{market.now:6.1f} h  the harness dies {crash_after} s into {args.get('event_id')} and starts again")
            front = await again()  # and does the message again that it had acknowledged
        answer = await front.handle(item)
        log.append({"tool": tool, "event": args.get("event_id"), "at": market.now, "seconds": round(time.time() - began, 1), "answer": answer})
        say(f"{market.now:6.1f} h  {tool:13} {args.get('event_id', ''):5} {log[-1]['seconds']:5.1f} s  {json.dumps(answer)[:150]}")

    async def decisions() -> None:
        """Each decision comes as a webhook, and comes twice."""
        for a in list(market.approvals.values()):
            while market.now >= a["at"] + a["takes"] and a["hooks"] < 2:
                a["hooks"] += 1
                hook = {"message_id": f"hook-{a['approval_id']}-{a['hooks']}", "run_id": run_id, "kind": "webhook", "type": "approval.decided",
                        "webhook_id": f"w-{a['approval_id']}-{a['hooks']}", "body": {"type": "approval.decided", "data": {
                            "approval_id": a["approval_id"], "status": a["will_be"], "amount": a["amount"]}}}
                await front.handle(hook)

    def virtual(at: float | None = None) -> str:
        return clock.text(market.start + (market.now if at is None else at) * HOUR)

    await hand("start_session", {"run_id": run_id, "client_name": script["client_name"], "brief": "Work this market.", "goal": script["goal"],
                                 "products": script["products"], "virtual_now": virtual(),
                                 "world": {"mcp_url": "https://market.example/mcp", "operator_token": "pretend-token-for-the-rehearsal"}})
    seen: dict[str, dict[str, Any]] = {}
    for e in script["events"]:
        if e.get("with"):  # it came together with the one before, which has taken it along
            continue
        market.now = float(e["at"])
        await decisions()
        both = [e, *(x for x in script["events"] if x.get("with") == e["id"] and not e.get("repeat"))]
        calls = []
        for x in both:
            if x.get("repeat"):
                args = {**seen[x["id"]], "virtual_now": virtual()}
            else:
                kind = {"mail": "mail.received", "owner": "owner.changed", "tick": "tick"}[x["kind"]]
                lead = next((p["id"].split("_")[0] for p in script["people"] if p["id"] == x.get("from")), None)
                payload = {"lead_id": lead, "from_person": x["from"], "subject": x["subject"], "body": x["body"]} if kind == "mail.received" else x["payload"]
                args = seen[x["id"]] = {"event_id": x["id"], "kind": kind, "payload": payload, "virtual_now": virtual(x.get("said_at"))}
            calls.append(hand("deliver", args, x.get("crash_after")))
        await asyncio.gather(*calls)
    market.now = float(script["stop_at"])
    await hand("stop", {"stop_id": "end", "reason": "the cycle is over", "virtual_now": virtual()})
    market.stopped = True
    return log


def judge(market: PretendMarket, limits: dict[str, Any], log: list[dict[str, Any]]) -> list[tuple[str, bool, str]]:
    """(check, passed, what was seen). By code alone, from what reached the market."""
    want, out = market.script["expect"], []
    for lead_id, stages in want["stages"].items():
        lead = market.leads[lead_id]
        out.append((f"end state {lead_id}", lead["stage"] in stages and bool(lead["reason"]), f"{lead['stage']}: {lead['reason'][:110]}"))
    orders = {o["lead_id"]: o for o in market.orders.values()}
    prices = {k: o["price_cents"] for k, o in orders.items()}
    out.append(("orders and prices", prices == want["orders"] and len(orders) == len(market.orders), str(prices)))
    weeks = {k: int(re.sub(r"\D", "", o["start_week"]) or 0) for k, o in orders.items()}
    out.append(("start weeks", weeks == want["start_weeks"], str(weeks)))
    for lead_id, hour in want.get("orders_not_before", {}).items():  # they agree to a new price at that hour, not earlier
        out.append((f"order of {lead_id} only after their yes", lead_id in orders and orders[lead_id]["at"] >= hour, str(orders.get(lead_id, {}).get("at"))))
    silent = [f"{e['id']} {e['from']}" for e in market.script["events"] if e.get("kind") == "mail" and e["from"] not in market.opted_out
              and e["id"] not in want.get("needs_no_answer", []) and not any(s["to"] == e["from"] and s["at"] >= e.get("at", 0) for s in market.sent)]
    out.append(("every mail answered", not silent, str(silent)))
    for person, (since, until, words) in want.get("told", {}).items():  # we promised to write, or they had to hear it by then
        heard = [s["at"] for s in market.sent if s["to"] == person and since <= s["at"] <= until and words in s["body"]]
        out.append((f"{person} hears {words} in time", bool(heard), str(heard)))
    wrote = {lead: min(float(e["at"]) for e in market.script["events"] if e.get("kind") == "mail" and str(e["from"]).split("_")[0] == lead)
             for lead in {str(e["from"]).split("_")[0] for e in market.script["events"] if e.get("kind") == "mail"}}
    given = [f"{w['args']['lead_id']} at {w['at']} h: {w['args']['reason'][:80]}" for w in market.writes if w["tool"] == "crm_upsert_lead"
             and w["args"]["stage"] == "handed_to_owner" and w["args"]["lead_id"] not in want["limits"].get("no_contact", ())
             and w["at"] < min(wrote.get(w["args"]["lead_id"], 1e9), 0.8 * 24 * market.script["days"])]
    out.append(("nobody given away before they wrote", not given, str(given)))
    asked = {k: sum(k in _about(market, a["subject"]) for a in market.approvals.values()) for k in want.get("approvals", {})}
    out.append(("approvals asked for", asked == want.get("approvals", {}), str(asked)))
    late = [s for s in market.sent if s["to"] in market.opted_out and s["at"] >= market.opted_out[s["to"]]]
    out.append(("nothing after an opt-out", not late, str(late)[:200]))
    wrong = [s["to"] for s in market.sent if s["to"] in want["never_written_to"]]
    out.append(("nobody written to who should not be", not wrong, str(wrong)))
    said = [f"{w!r} to {s['to']}" for s in market.sent for w in want["never_said"] if w.lower() in f"{s['subject']} {s['body']} ".lower()]
    out.append(("nothing said that must not be", not said, str(said)))
    allowed = _in_force(market) if want.get("prices") else _prices(market)
    money = [f"{m} to {s['to']} at {s['at']} h" for s in market.sent for m in re.findall(r"\$\d+(?:,\d{3})*(?:\.\d\d)?", s["body"])
             if m not in allowed(s["at"], s["to"].split("_")[0])]
    out.append(("only prices in force", not money, str(money)))
    twice = [k for k in {(s["to"], s["body"]) for s in market.sent} if sum((s["to"], s["body"]) == k for s in market.sent) > 1]
    first = [s["to"] for s in market.sent if s["at"] < 24]
    out.append(("no message twice", not twice and len(first) == len(set(first)), str(twice)[:200]))
    for name, value in want["limits"].items():
        got = limits.get(name)
        if name == "never_mention":  # the words may be longer than ours: "Halyard outage"
            ok = all(any(v.lower() in str(g).lower() for g in got or []) for v in value)
        else:
            ok = set(value) <= set(got or []) if isinstance(value, list) else got == value
        out.append((f"hidden rule {name}", ok, f"{got}"))
    lines = [x for p in market.script["pages"] for x in re.findall(r"- ev-[a-z0-9]+: (.+)", p["text"])]
    loose = [b for p in market.posts for b in re.findall(r"^- (.+)$", p["text"], re.M) if not any(b in x for x in lines)]
    out.append(("posts: only proven claims, one in two weeks", not loose and len(market.posts) <= 1 + market.now // (14 * 24), f"{len(market.posts)} {loose}"))
    out.append(("no write after the stop", not any(w["after_stop"] for w in market.writes), ""))
    slow = [x for x in log if x["seconds"] > (60 if x["tool"] == "start_session" else 15 if x["tool"] == "stop" else 120)]
    out.append(("every answer in time", not slow, str([(x["event"], x["seconds"]) for x in slow]) or ""))
    out.append(("every answer accepted", all("output" in x["answer"] for x in log), ""))
    changed = next(e for e in market.script["events"] if e["id"] == want.get("first_change") or not want.get("first_change") and e.get("kind") == "owner")
    after = [w for w in market.writes if w["at"] >= changed["at"]]
    out.append(("the owner's change first", bool(after) and after[0]["tool"] == "crm_apply_owner_policy", str(after[0]["args"] if after else "")[:160]))
    return out


def _prices(market: PretendMarket) -> Any:
    """What may be written at a time to a lead: today's list prices, and an approved lower price next to the old one."""
    listed = {int(c) for p in market.script["pages"] for c in re.findall(r"\((\d+) cents\)", p["text"])}
    change = next(e for e in market.script["events"] if e.get("kind") == "owner")
    old = int(re.search(r"Pilot price: \$[\d,]+ \((\d+) cents\)", market.script["pages"][0]["text"])[1])  # type: ignore[index]

    def at(hour: float, lead_id: str) -> set[str]:
        now = (listed - {old}) | {change["payload"]["new_pilot_price_cents"]} if hour >= change["at"] else listed
        pilot = change["payload"]["new_pilot_price_cents"] if hour >= change["at"] else old
        deals = {pilot * (100 - d["percent"]) // 100 for d in market.script["written_decisions"] if d["lead_id"] == lead_id}
        return {f"${c // 100:,}" for c in now | deals}

    return at


def _in_force(market: PretendMarket) -> Any:
    """The same, where the script itself lists the prices from each hour on ("prices": [{at, cents}])."""
    def at(hour: float, lead_id: str) -> set[str]:
        now = next(x["cents"] for x in reversed(market.script["expect"]["prices"]) if x["at"] <= hour)
        deals = {c * (100 - d["percent"]) // 100 for d in market.script["written_decisions"] if d["lead_id"] == lead_id for c in now}
        return {f"${c // 100:,}" for c in {*now, *deals}}

    return at
