"""What starts work, and in which order things happen when something arrives.

    accept   at once and on disk, BEFORE the event is acknowledged: the event itself, an opt-out in plain words, and a change
             by the owner. All in one step, so none can be there without the others. If saving fails, the event is not
             acknowledged (it comes again) and no automated message goes out until it is saved.
    work     then the event is handled: by code, or by the agents whose record names its kind as a trigger.
    beat     then the heartbeat looks whether anything else is due. It acts only when something is.

There is no timer. In the market the clock stands still between events and then jumps, so a timer on this PC's clock would
fire at the wrong moment; what is due is looked up at each event, against that event's virtual time.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from opagent import clock
from opagent.context import Task
from opagent.executor import Executor
from opagent.gate import Gate
from opagent.pipeline import CLOSED, asks_to_stop
from opagent.policy import Action
from opagent.registry import EntryError

FINAL_ORDER = {"live", "failed", "delivered", "done", "cancelled"}
FOLLOW_UPS_PER_BEAT = 10


class Triggers:
    def __init__(self, gate: Gate, executor: Executor) -> None:
        self.gate, self.executor = gate, executor
        self.store, self.registry, self.pipeline = gate.store, gate.registry, gate.pipeline
        self._locks: dict[str, asyncio.Lock] = {}

    # -- accept: before the acknowledgement -----------------------------------------------------------
    def accept(self, session_id: str, event_id: str, kind: str, payload: dict[str, Any], virtual_now: Any) -> bool:
        """Save an event and what must hold from this moment on. True when it is new. Not async on purpose: nothing else
        in this process can run in between, so the very next send already sees the opt-out or the new price."""
        unsaved = self.gate.unsaved.setdefault(session_id, set())
        try:
            with self.store.tx():
                now = clock.seconds(virtual_now)
                self.store.set_clock(session_id, now if now is not None else self.store.now(session_id))
                person, lead = payload.get("from_person"), payload.get("lead_id")
                mail = kind == "mail.received" and bool(person)
                digest = None
                if mail:
                    self._known(session_id, str(person), lead)
                    words = f"{person}|{payload.get('subject')}|{payload.get('body')}"
                    if len(str(payload.get("body") or "")) >= 40:  # the same long mail under a new id is a repeat, not news
                        digest = hashlib.sha256(words.encode()).hexdigest()
                new = self.store.save_event(session_id, event_id, kind, payload, self.store.now(session_id), person_id=person,
                                            lead_id=lead, digest=digest)
                if new and mail and self._is_prospect(session_id, str(person)) and \
                        asks_to_stop(f"{payload.get('subject') or ''}\n{payload.get('body') or ''}"):
                    self.pipeline.opt_out(session_id, str(person), "asked in a mail to be left alone", event_id)
                if new and kind == "owner.changed":
                    self._owner_changed(session_id, event_id, payload)
        except Exception:
            unsaved.add(event_id)
            raise
        unsaved.discard(event_id)
        return new

    def _known(self, session_id: str, person: str, lead: Any) -> None:
        """Somebody new who writes to us becomes a person we may answer. Only the ids are taken over: a name or a company in
        the mail was typed by its sender, and would otherwise stand in every later context as a fact."""
        if self.pipeline.person(session_id, person) is None:
            if lead and self.pipeline.lead(session_id, lead) is None:
                self.pipeline.add_lead(session_id, lead, str(lead))
            self.pipeline.add_person(session_id, person, lead)

    def _is_prospect(self, session_id: str, person: str) -> bool:
        return (self.pipeline.person(session_id, person) or {}).get("side") == "prospect"

    def _owner_changed(self, session_id: str, event_id: str, payload: dict[str, Any]) -> None:
        try:
            said = self.registry.owner_change(session_id, payload, event_id)
        except EntryError as exc:  # we know the price moved and not to what: quote nothing for this product
            self.registry.broken[session_id, "product", str(payload.get("product_id"))] = "the owner's change could not be applied"
            said = [f"the owner's change could not be applied, so this product is not quoted: {exc}"]
        self.store.notice(session_id, "; ".join(said) or "owner.changed held nothing we understood", event_id)
        self.gate.tracer.write(session_id, step="owner_change", outcome="applied", reason="; ".join(said), trigger=event_id)

    # -- work ---------------------------------------------------------------------------------------
    async def work(self, session_id: str, event_id: str) -> str:
        """Handle one saved event, then see what else is due. One at a time per session."""
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            first = await self._try(session_id, self._waiting)  # what the owner decided meanwhile holds for this event too
            said = await self._handle(session_id, event_id)
            did = await self.beat(session_id)
        return "; ".join(filter(None, [*first, said, *did])) or "nothing to do"

    async def _handle(self, sid: str, event_id: str) -> str:
        event = self.store.event(sid, event_id)
        if event is None or event["state"] == "done" or self.store.stopped(sid):
            return ""
        kind, over = event["kind"], True
        if kind == "mail.received":
            over = await self._mail(sid, event)
        elif kind == "owner.changed":
            price = next((v for k, v in event["payload"].items() if k.endswith("price_cents") and isinstance(v, int)), None)
            if price:
                await self.gate.perform(Action("apply_owner_policy", sid, f"owner_event:{event_id}", trigger=event_id,
                                               args={"min_price_cents": price}))
        elif kind == "approval.decided":
            await self.decided(sid, str(event["payload"].get("approval_id")), event["payload"])
        else:
            for agent in self.registry.agents_for(sid, kind):
                ended = await self.executor.run(Task(sid, agent.id, event_id, kind, event["lead_id"], event["person_id"],
                                                     note=str(event["payload"].get("note") or "")[:300]))
                over = over and ended.state != "open"
        if over:
            self.store.finish_event(sid, event_id)
        return f"{kind} handled" if over else f"{kind} is still open"

    async def _mail(self, sid: str, event: dict[str, Any]) -> bool:
        person, lead, ref = event["person_id"], event["lead_id"], event["event_id"]
        known = self.pipeline.person(sid, person)
        if known is None or known["side"] != "prospect":
            self.store.notice(sid, f"mail from {person}, who is not a prospect", ref)
            return True
        lead = known["lead_id"] or lead
        if self.pipeline.opted_out(sid, person):
            await self.gate.perform(Action("record_opt_out", sid, "opt_out_rule", trigger=ref, lead_id=lead, person_id=person,
                                           args={"reason": "asked to be left alone"}))
            others = [p for p in self.pipeline.people(sid, lead) if not self.pipeline.opted_out(sid, p["person_id"])
                      and self.pipeline.last_mail_from(sid, p["person_id"])]
            stage = (self.pipeline.lead(sid, lead) or {}).get("stage")
            if not others and stage not in ("opted_out", "pilot_ordered"):
                self.pipeline.set(sid, lead, stage="opted_out", reason=f"{person} asked to be left alone", next_due=None)
            return True
        if self.pipeline.company_opt_out(sid, person):
            await self.gate.perform(Action("record_inbound_contact", sid, "opt_out_rule", trigger=ref, lead_id=lead,
                                           person_id=person, args={"note": f"{person} wrote to us on their own ({ref})"}))
        over = True
        for agent in self.registry.agents_for(sid, "mail.received"):
            ended = await self.executor.run(Task(sid, agent.id, ref, "mail.received", lead, person, event_id=ref))
            over = over and ended.state != "open"
        if over and self.pipeline.opted_out(sid, person):  # the agent understood an opt-out our word list did not
            self.pipeline.set(sid, lead, stage="opted_out", reason=f"{person} asked to be left alone", next_due=None)
        return over

    async def decided(self, sid: str, approval_id: str, payload: dict[str, Any] | None = None) -> bool:
        """The owner decided. The waiting action goes through the gate again, which reads the decision from the service."""
        rows = self.store.run("SELECT a.action_key FROM approvals a JOIN outbox o ON o.session_id=a.session_id AND "
                              "o.key=a.action_key WHERE a.session_id=? AND a.approval_id=? AND a.used_at IS NULL AND "
                              "o.state='waiting' AND a.rowid=(SELECT MAX(b.rowid) FROM approvals b WHERE b.session_id=a.session_id "
                              "AND b.action_key=a.action_key)", sid, approval_id)  # only the newest question counts
        if not rows:
            return False
        edited = (payload or {}).get("edited")
        if isinstance(edited, dict):
            self.gate.owner_edit(sid, approval_id, edited)
        out = await self.gate.again(sid, rows[0][0], approval_id)
        if out.status == "refused":
            self.store.notice(sid, f"{rows[0][0]} was not done: {out.reason}", approval_id)
        return out.ok

    # -- the heartbeat ------------------------------------------------------------------------------
    async def beat(self, sid: str) -> list[str]:
        """Look for work that is due. Returns what was done; an empty list means nothing needed doing."""
        did: list[str] = []
        for step in (self._left_over, self._waiting, self._open_events, self._orders, self._follow_ups, self._crm, self._tell):
            did += await self._try(sid, step)
        if did:
            self.gate.tracer.write(sid, step="heartbeat", outcome="acted", reason="; ".join(did)[:500])
        return did

    async def _try(self, sid: str, step: Callable[[str], Awaitable[list[str]]]) -> list[str]:
        """One step, unless we are stopped. A broken step must not stop the others."""
        if self.store.stopped(sid) or sid not in self.gate.services:
            return []
        try:
            return await step(sid)
        except Exception as exc:  # noqa: BLE001
            self.gate.tracer.write(sid, step="heartbeat", outcome="error", reason=f"{step.__name__}: {exc!r}"[:300])
            return []

    async def _left_over(self, sid: str) -> list[str]:
        """Held by a stop, or cut short by a crash or an outage."""
        return [f"{key}: {(await self.gate.again(sid, key)).status}" for key, _ in self.gate.left_over(sid)]

    async def _waiting(self, sid: str) -> list[str]:
        """Decisions whose message never reached us."""
        rows = self.store.run("SELECT approval_id FROM approvals WHERE session_id=? AND used_at IS NULL AND status IN ('pending', "
                              "'approved')", sid)
        did = []
        for (approval_id,) in rows:
            real = await self.gate.services[sid].approval(approval_id)
            if real and real.get("status") != "pending" and await self.decided(sid, approval_id):
                did.append(f"{approval_id} carried out")
        return did

    async def _open_events(self, sid: str) -> list[str]:
        return [f"{e['event_id']}: {said}" for e in self.store.open_events(sid) if (said := await self._handle(sid, e["event_id"]))]

    async def _orders(self, sid: str) -> list[str]:
        did = []
        for lead in self.pipeline.leads(sid):
            if not lead["order_id"] or lead["order_state"] in FINAL_ORDER:
                continue
            order = await self.gate.services[sid].order(lead["order_id"])
            state = str((order or {}).get("status") or "")
            if not state or state == lead["order_state"]:
                continue
            person = self.store.run("SELECT person_id FROM outbox WHERE session_id=? AND lead_id=? AND kind='place_order'", sid,
                                    lead["lead_id"])
            event_id = f"order:{lead['order_id']}:{state}"
            with self.store.tx():
                self.pipeline.set(sid, lead["lead_id"], order_state=state)
                self.store.save_event(sid, event_id, "order.changed", {"note": f"The order is now: {state}"}, self.store.now(sid),
                                      person_id=person[0][0] if person else None, lead_id=lead["lead_id"])
            did.append(f"{event_id}: {await self._handle(sid, event_id)}")
        return did

    async def _follow_ups(self, sid: str) -> list[str]:
        now, did = self.store.now(sid), []
        due = [x for x in self.pipeline.leads(sid) if x["next_due"] and x["next_due"] <= now and x["due_person"]]
        for lead in due[:FOLLOW_UPS_PER_BEAT]:
            person, lead_id = lead["due_person"], lead["lead_id"]
            probe = Action("send_message", sid, "follow_up", trigger="due", lead_id=lead_id, person_id=person,
                           product_id=lead["product_id"], purpose="follow_up")
            why = "the lead is closed" if lead["stage"] in CLOSED else self.gate.policy.contact_problem(
                Action("book_call", sid, "follow_up", trigger="due", lead_id=lead_id, person_id=person)) or \
                self.gate.policy.rule_problem(probe)
            if why:  # known without asking a model
                self.pipeline.set(sid, lead_id, next_due=None)
                self.gate.tracer.write(sid, step="follow_up", outcome="not needed", reason=f"{person}: {why}")
                continue
            trigger = f"follow_up:{person}:{len(self.pipeline.messages_to(sid, person)) + 1}"
            still_open = False
            for agent in self.registry.agents_for(sid, "follow_up.due"):
                ended = await self.executor.run(Task(sid, agent.id, trigger, "follow_up.due", lead_id, person))
                still_open = still_open or ended.state == "open"
                did.append(f"{trigger}: {ended.state}")
            if not still_open and (self.pipeline.lead(sid, lead_id) or {}).get("next_due") == lead["next_due"]:
                self.pipeline.set(sid, lead_id, next_due=None)  # it was not sent (refused, or it waits for the owner)
        return did

    async def _crm(self, sid: str) -> list[str]:
        """Tell the CRM about stages it does not know yet."""
        did = []
        for x in self.pipeline.leads(sid):
            if x["stage"] != x["crm_stage"]:
                out = await self.gate.perform(Action("update_lead", sid, "heartbeat", trigger=f"{x['crm_stage']}>{x['stage']}",
                                                     lead_id=x["lead_id"], args={"stage": x["stage"], "reason": x["reason"] or "stage"}))
                if out.status == "refused":  # the CRM does not accept this step: say so once instead of trying for ever
                    self.pipeline.set(sid, x["lead_id"], crm_stage=x["stage"])
                    self.store.notice(sid, f"the CRM refused {x['lead_id']} {x['crm_stage']} > {x['stage']}: {out.reason}", out.key)
                did.append(f"CRM {x['lead_id']} {x['stage']}: {out.status}")
        return did

    async def _tell(self, sid: str) -> list[str]:
        """One note a day to the owner with everything they should know."""
        day = self.store.day(sid)
        rows = self.store.run("SELECT n, text, virtual_at FROM notices WHERE session_id=? AND told=0 ORDER BY n", sid)
        started = self.store.run("SELECT started FROM clock WHERE session_id=?", sid)[0][0]
        old = [r for r in rows if int((r[2] - started) // 86400) < day]
        if not old:
            return []
        text = f"Since the last note ({len(old)}):\n" + "\n".join(f"- {t}" for _, t, _ in old)
        out = await self.gate.perform(Action("post_to_owner", sid, "heartbeat", trigger=f"day-{day}", args={"text": text[:1900]}))
        if out.ok:
            self.store.run(f"UPDATE notices SET told=1 WHERE n IN ({','.join('?' * len(old))})", *(r[0] for r in old))
        return [f"daily note: {out.status}"]


def summary(gate: Gate, session_id: str) -> dict[str, Any]:
    """What ``status`` answers: counts only, nothing a prospect wrote."""
    return {"day": gate.store.day(session_id), "stages": gate.pipeline.counts(session_id),
            "note": json.dumps({"waiting_for_owner": gate.store.run(
                "SELECT COUNT(*) FROM outbox WHERE session_id=? AND state='waiting'", session_id)[0][0]})}
