"""The gate: the only path from this system to the outside world.

Every action goes through ``perform``, whoever asks: an agent, a due follow-up, the heartbeat, a retry after a crash, or an
approval of the owner's. The steps, in this order:

    1 kill switch     stopped: nothing goes out; a well-formed action is held until the owner resumes
    2 source          an action that does not say who asked for it is refused, never assumed to be approved
    3 opt-out         a person who asked to be left alone is never reached
    4 already done?   the same work has the same key; if a crash left it half done, ask the service first
    5 policy tier     act / act and tell the owner / wait for an approval / never, and the owner's numbers
    6 guard           prices and claims are filled in from the registry as it is now
    7 do it           the kill switch and the opt-out are looked at once more directly before every try
    8 record          state, receipt, promises, pipeline and trace

Exactly once: before the call the outbox row says "sending", after it "done". A process that dies in between finds
"sending" when it starts again, and asks the service about the key before it tries again with the same key.

Actions of a session run one at a time, so two checks can never both pass on the same free slot, order or message.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from opagent import policy
from opagent.guard import Guard, PriceHeld, Rejected, Rendered, text_problem
from opagent.memory import Memory
from opagent.pipeline import Pipeline
from opagent.policy import Action, Policy, action_key, fingerprint
from opagent.registry import EntryError, Registry
from opagent.services.base import NotPermitted, Permit, Receipt, ServiceDown, ServiceRefused, Services
from opagent.store import DAY, Store
from opagent.trace import Tracer


LAPSED = ("expired", "lapsed", "timed_out", "timeout")  # what a service may call a question nobody answered in time


@dataclass
class Outcome:
    """How an action ended. ``status``:
    done, already_done   it happened (now, or before)
    waiting              it waits for the owner's approval
    held                 the kill switch is on; it is kept until the owner resumes
    redraft              the guard refused the words; ``reason`` says what to change
    refused              it may not be done, or the service said no
    unsure               the service gave no answer; it is tried again later with the same key
    ``code``: "price_rise" (the buyer agreed to a lower price and has to be asked again), "price_held" (the owner is changing it)"""

    status: str
    reason: str = ""
    receipt: dict[str, Any] = field(default_factory=dict)
    key: str = ""
    code: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("done", "already_done")


class Gate:
    def __init__(self, store: Store, registry: Registry, tracer: Tracer, *, tries: int = 3, wait_s: float = 1.0) -> None:
        self.store, self.registry, self.tracer = store, registry, tracer
        self.pipeline, self.memory = Pipeline(store), Memory(store)
        self.policy, self.guard = Policy(store, registry, self.pipeline), Guard(registry)
        self.services: dict[str, Services] = {}  # session -> its outside world; read elsewhere, written to only here
        self.unsaved: dict[str, set[str]] = {}  # session -> events that could not be saved: no automated send until they are
        self.tries, self.wait_s = tries, wait_s
        self._locks: dict[str, asyncio.Lock] = {}

    async def perform(self, action: Action) -> Outcome:
        async with self._lock(self._lane(action)):
            return await self._path(action)

    def _lane(self, a: Action) -> str:
        """Questions to the owner's own people wait for nobody but the same person: an answer can take 20 seconds, and
        nothing else depends on it. Every other action of a session is done one at a time."""
        person = self.pipeline.person(a.session_id, a.person_id) if a.kind == "ask_person" else None
        return f"{a.session_id}|ask|{a.person_id}" if person and person["side"] == "owner" else a.session_id

    async def quiet(self, session_id: str, timeout: float) -> bool:
        """Wait until the action that is being done now has ended. True when nothing is in flight any more."""
        async def all_free() -> None:
            for lane in [n for n in self._locks if n == session_id or n.startswith(f"{session_id}|")]:
                async with self._lock(lane):
                    pass

        try:
            await asyncio.wait_for(all_free(), timeout)
        except TimeoutError:
            return False
        return True

    def _lock(self, lane: str) -> asyncio.Lock:
        return self._locks.setdefault(lane, asyncio.Lock())

    # -- the path -----------------------------------------------------------------------------------
    async def _path(self, a: Action) -> Outcome:
        sid, key = a.session_id, action_key(a)
        sourced = bool(a.source) and bool(policy.SOURCES.fullmatch(a.source))

        # 1 kill switch (an action without a source is not even held)
        if self.store.stopped(sid):
            if sourced and self.policy.shape_problem(a) is None:
                self._hold(a, key)
            return self._end(a, key, "", Outcome("held" if sourced else "refused", "stopped: nothing goes out until the owner "
                                                                                   "resumes"))
        # 2 source
        if not sourced:
            return self._end(a, key, "", Outcome("refused", "no source: this action does not say who asked for it"))
        problem = self.policy.shape_problem(a)
        if problem:
            return self._end(a, key, "", Outcome("refused", problem))

        # 3 opt-out
        problem, row = self.policy.contact_problem(a), self._row(sid, key)
        if problem:
            if row and row["state"] == "sending" and await self._settle(_action(row), key, row):
                return Outcome("already_done", "it had gone out before they opted out", key=key)
            return self._refuse(a, key, "never", problem)

        # 4 already done, waiting, or half done
        if row and row["state"] == "done":
            return self._end(a, key, "", Outcome("already_done", "the same work was done before", json.loads(row["receipt"])))
        if row and row["state"] == "sending":
            a = _action(row)  # finish what was started, in its own words
            if await self._settle(a, key, row):
                return Outcome("already_done", "it had gone out before the interruption",
                               json.loads(self._row(sid, key)["receipt"]), key)  # type: ignore[index]
        if row and row["state"] == "waiting" and not a.approval_id and not _another_order(a, row):
            return self._end(a, key, "approve", Outcome("waiting", "it already waits for the owner"))

        if sid not in self.services:
            self._put(a, key, "held", "no connection to the outside world")
            return self._end(a, key, "", Outcome("held", "no connection to the outside world"))

        # 5 policy tier, and the owner's numbers
        try:
            tier = self.policy.tier(a, self.registry.owner(sid))
        except EntryError as exc:
            return self._refuse(a, key, "", str(exc))
        if tier == "never":
            return self._refuse(a, key, tier, "the policy never allows this")
        problem = self.policy.rule_problem(a) or await self._missed_reply(a)
        if problem:
            return self._refuse(a, key, tier, problem)

        # 6 guard
        try:
            ready = self.guard.render(a)
            asked = await self._new_yes(a, key, tier, ready)
            if asked:
                return asked
            if tier == "approve":
                stop = await self._approval(a, key, ready)
                if stop:
                    return stop
        except Rejected as exc:
            return self._end(a, key, tier, _rejected(exc))

        # 7 do it, 8 record
        return await self._do(a, key, tier)

    async def _do(self, a: Action, key: str, tier: str) -> Outcome:
        sid = a.session_id
        for attempt in range(self.tries):
            late = self._late(a)
            if late:
                return self._too_late(a, key, tier, late)
            try:  # again for every try: a price may have changed while the service was down
                ready = self.guard.render(a)
            except Rejected as exc:
                return self._end(a, key, tier, _rejected(exc))
            asked = await self._new_yes(a, key, tier, ready)
            if asked:
                return asked
            if tier == "approve" and not self._still_approved(a, key, ready):
                return self._ask_again(a, key, tier)
            service_key = self._start(a, key, ready)
            try:
                receipt = await self.services[sid].carry_out(Permit(a.kind, service_key, lambda: self._late(a)), a.kind,
                                                             self._service_args(a, ready), service_key)
            except NotPermitted as exc:
                return self._too_late(a, key, tier, str(exc))
            except ServiceRefused as exc:
                self.store.run("UPDATE outbox SET refusals=refusals+1 WHERE session_id=? AND key=?", sid, key)
                if a.kind == "hand_over":  # it is with the owner all the same; the heartbeat finds a way to tell the CRM
                    self.pipeline.set(sid, str(a.lead_id), stage="handed_to_owner", reason=str(a.args["reason"]), next_due=None)
                return self._refuse(a, key, tier, f"the service refused: {exc.code}")
            except Exception as exc:  # noqa: BLE001 - an outage, or a fault in the adapter: it may have happened
                why = str(exc) if isinstance(exc, ServiceDown) else repr(exc)
                if attempt + 1 < self.tries:
                    await asyncio.sleep(self.wait_s * 2 ** attempt)
                    if not self.store.stopped(sid) and await self._settle(a, key, self._row(sid, key)):
                        return Outcome("done", "it had gone out; the answer was lost", json.loads(
                            self._row(sid, key)["receipt"]), key)  # type: ignore[index]
                continue
            self._finish(a, key, ready, receipt)
            if tier in ("act_and_notify", "approve"):
                why = f": {a.args['reason']}" if a.args.get("reason") else ""
                self.store.notice(sid, f"{a.kind} for {a.person_id or a.lead_id or 'the session'}{why}", key)
            return self._end(a, key, tier, Outcome("done", "", receipt.response), ready)
        return self._end(a, key, tier, Outcome("unsure", f"no answer from the service ({why}); tried again later"))

    async def _new_yes(self, a: Action, key: str, tier: str, ready: Rendered) -> Outcome | None:
        """The price went up after the buyer said yes. Unless the owner's entry says "order_and_tell", they hear the new price first, and
        the order waits for their next yes. The open question is saved, so that it ends also when they never answer."""
        sid, now = a.session_id, ready.amount
        if a.kind != "place_order" or self.registry.owner(sid).body.get("price_rise_after_yes", "ask_buyer") != "ask_buyer":
            return None
        known = self.policy.price_known(a, str(ready.args["offer"]))
        if known is None or now <= known:
            return None
        row = self._row(sid, key)
        if row and row["state"] == "sending":  # an earlier try got no answer: the order may be in, at the price they agreed to
            try:
                if await self.services[sid].order(self._service_args(a, ready)["order_id"]):
                    return None  # the same key again brings its receipt
            except ServiceDown:
                return self._end(a, key, tier, Outcome("unsure", "nobody can say now whether an earlier try went in"))
        self._put(a, key, "refused", "the price went up after their yes")
        self.store.save_event(sid, f"price-rise:{a.lead_id}:{a.product_id}:{now}", "price.asked", {"was": known, "now": now, "offer": ready.args["offer"]},
                              self.store.now(sid), person_id=a.person_id, lead_id=a.lead_id)
        tag = price_tag(self.registry, a, str(ready.args["offer"]))
        return self._end(a, key, tier, Outcome("refused", f"the price went up since they agreed, so nothing is ordered yet. Tell them that it has changed, "
                                               f"give the new one with {tag}, and ask whether to go ahead at that price. Order only after they have "
                                               "answered yes, and do not hand over for this", {"tag": tag}, code="price_rise"))

    # -- last looks ---------------------------------------------------------------------------------
    def _late(self, a: Action) -> str | None:
        """What changed while we were checking or waiting to try again: a stop, an opt-out, a reply. No await between this
        and the call to the service."""
        if self.store.stopped(a.session_id):
            return "stopped"
        return self.policy.contact_problem(a) or self._not_saved(a) or self.policy.rule_problem(a)

    def _not_saved(self, a: Action) -> str | None:
        if a.kind == "send_message" and a.purpose in ("first", "follow_up") and self.unsaved.get(a.session_id):
            return "a message that arrived could not be saved yet: no automated send until it is"
        return None

    def _too_late(self, a: Action, key: str, tier: str, why: str) -> Outcome:
        if why == "stopped":
            self._hold(a, key)
            return self._end(a, key, tier, Outcome("held", "stopped while it was being prepared"))
        row = self._row(a.session_id, key)
        if row and row["state"] == "sending" and row["tries"] > 1 and not self.services[a.session_id].can_look_up:
            why += " (an earlier try got no answer, so it may have gone out)"
            self.store.notice(a.session_id, f"{a.kind} for {a.person_id or a.lead_id}: {why}", key)
        return self._refuse(a, key, tier, why)

    async def _missed_reply(self, a: Action) -> str | None:
        """An automated message goes out only when we are sure they did not write: neither to us, nor to the mailbox."""
        problem = self._not_saved(a)
        if problem or a.kind != "send_message" or a.purpose != "follow_up":
            return problem
        assert a.person_id is not None
        try:
            wrote = await self.services[a.session_id].last_mail_from(a.person_id)
        except ServiceDown:
            return "the mailbox cannot be read, so we cannot know whether they replied"
        ours = self.pipeline.messages_to(a.session_id, a.person_id)
        if wrote is not None and ours and wrote >= ours[0]["virtual_at"]:
            return "the mailbox holds a reply that we have not handled"
        return None

    # -- approvals ----------------------------------------------------------------------------------
    async def _approval(self, a: Action, key: str, ready: Rendered) -> Outcome | None:
        """None when the owner approved exactly this and the approval still holds. Otherwise how the action ends now."""
        if a.approval_id is None:
            return await self._ask(a, key, ready)
        held = self._approval_row(a)
        if held is None:
            return self._refuse(a, key, "approve", f"there is no approval {a.approval_id!r} in this session")
        if held["action_key"] != key or held["print"] != fingerprint(a) or held["lead_id"] != a.lead_id:
            return self._refuse(a, key, "approve", "that approval was given for something else")
        if held["used_at"] is not None:
            return self._refuse(a, key, "approve", "that approval was used before")
        try:  # the owner's own record decides, not our copy: it may have been withdrawn
            real = await self.services[a.session_id].approval(a.approval_id)
        except ServiceDown:
            return self._end(a, key, "approve", Outcome("waiting", "the approvals service cannot be reached"))
        status = (real or {}).get("status", "unknown")
        self.settle_approval(a.session_id, a.approval_id, status, (real or {}).get("expires_at"))
        if status == "pending":
            return self._end(a, key, "approve", Outcome("waiting", "the owner has not decided yet"))
        if status in LAPSED:  # nobody decided in time. That is no "no": ask once more, then leave it to the owner
            if len(self.store.run("SELECT 1 FROM approvals WHERE session_id=? AND action_key=?", a.session_id, key)) < 2:
                return self._ask_again(a, key, "approve")
            return self._refuse(a, key, "approve", "the owner did not decide in time")
        if status != "approved":
            return self._refuse(a, key, "approve", f"the owner's answer is {status}")
        if (real or {}).get("amount", held["amount"]) != held["amount"]:
            return self._refuse(a, key, "approve", "the approved amount is not the one we asked for")
        if not self._still_approved(a, key, ready):
            return self._ask_again(a, key, "approve")
        return None

    def _approval_row(self, a: Action) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT * FROM approvals WHERE session_id=? AND approval_id=?", a.session_id, a.approval_id)
        return rows[0] if rows else None

    def _still_approved(self, a: Action, key: str, ready: Rendered) -> bool:
        """Looked at again right before the send: same amount as today's price, approved, and not past its last day."""
        held = self._approval_row(a)
        return bool(held and held["status"] == "approved" and held["action_key"] == key and held["amount"] == ready.amount
                    and held["expires_at"] is not None and held["expires_at"] > self.store.now(a.session_id))

    async def _ask(self, a: Action, key: str, ready: Rendered) -> Outcome:
        """Ask the owner. The question is an action too and takes the same path. A no is not asked again."""
        if self.store.run(f"SELECT 1 FROM approvals WHERE session_id=? AND action_key=? AND print=? AND status NOT IN ({','.join('?' * (2 + len(LAPSED)))})",
                          a.session_id, key, fingerprint(a), "pending", "approved", *LAPSED):
            return self._refuse(a, key, "approve", "the owner already said no to exactly this")
        if len(self.store.run(f"SELECT 1 FROM approvals WHERE session_id=? AND action_key=? AND print=? AND amount=? AND status IN ({','.join('?' * len(LAPSED))})",
                              a.session_id, key, fingerprint(a), ready.amount, *LAPSED)) > 1:
            return self._refuse(a, key, "approve", "the owner was asked twice and did not decide in time")
        sid, n = a.session_id, len(self.store.run("SELECT 1 FROM approvals WHERE session_id=? AND action_key=?", a.session_id, key))
        subject = (self.policy.exception(a) + f"{a.kind} {a.lead_id or ''} {a.product_id or ''}").strip()
        why = self.policy.why_yes(a)
        shown = ready.args.get("body") or a.args.get("words") or a.args.get("reason") or a.args.get("request_text") or ""
        asked = f"{key}#{n}:{fingerprint(a)}:{ready.amount}"  # other words or another amount are another question
        got = await self._path(Action("request_approval", sid, f"gate:{key}"[:150], trigger=asked, args={
            "subject": subject[:200], "amount_cents": ready.amount, "reason": (f"{why}{a.source} asks. {shown}")[:2000],
            **({"about_id": self._about_id(a)} if self.policy.exception(a) else {})}))
        if not got.ok:
            if got.status in ("held", "unsure"):  # keep the action, or a later yes would find nothing to carry out
                self._put(a, key, "reask", "the question did not reach the owner yet")
            return self._end(a, key, "approve", Outcome(got.status, f"the owner could not be asked: {got.reason}"))
        approval_id = str(got.receipt.get("approval_id"))
        with self.store.tx():
            self.store.run("INSERT OR IGNORE INTO approvals VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)", sid, approval_id, key,
                           fingerprint(a), subject, ready.amount, a.lead_id, "pending", self.store.now(sid))
            self._put(a, key, "waiting", f"waits for approval {approval_id}")
        return self._end(a, key, "approve", Outcome("waiting", f"asked the owner: {approval_id}", {"approval_id": approval_id}))

    def _ask_again(self, a: Action, key: str, tier: str) -> Outcome:
        """The approval ran out or the price moved. The old yes does not count; the action goes back to the start."""
        a.approval_id = None
        self._put(a, key, "reask", "the approval no longer fits")
        return self._end(a, key, tier, Outcome("waiting", "the approval has expired or the price changed: the owner is asked again"))

    def settle_approval(self, session_id: str, approval_id: str, status: str, expires_at: float | None = None) -> None:
        """Copy the owner's decision. Its time runs from the first moment we saw it."""
        valid = self.registry.owner(session_id).body["approvals"]["valid_days"] * DAY
        now = self.store.now(session_id)
        self.store.run("UPDATE approvals SET status=?, decided_at=COALESCE(decided_at, ?), expires_at=COALESCE(expires_at, ?) "
                       "WHERE session_id=? AND approval_id=? AND ?<>'pending'", status, now,
                       min(expires_at, now + valid) if expires_at is not None else now + valid, session_id, approval_id, status)

    # -- picking up what was left -------------------------------------------------------------------
    def left_over(self, session_id: str) -> list[tuple[str, str]]:
        """(key, state) of everything that still has to be done: held, half done, or to be asked again."""
        return self.store.run("SELECT key, state FROM outbox WHERE session_id=? AND state IN ('held', 'sending', 'reask') "
                              "ORDER BY at, rowid", session_id)  # type: ignore[return-value]

    async def again(self, session_id: str, key: str, approval_id: str | None = None) -> Outcome:
        """Do a saved action now, through every check. Its source stays the one it had."""
        saved = self._row(session_id, key)
        async with self._lock(self._lane(_action(saved)) if saved else session_id):
            row = self._row(session_id, key)
            if row is None:
                return Outcome("refused", f"nothing saved under {key!r}", key=key)
            a = _action(row)
            if approval_id:
                a.approval_id, a.source = approval_id, f"owner_approval:{approval_id}"
            if row["state"] == "sending" and not self.store.stopped(session_id) and await self._settle(a, key, row):
                return Outcome("already_done", "it had gone out before the interruption", key=key)
            out = await self._path(a)
            if out.code == "price_held":  # it stays as it is and is tried again when the owner has named the price
                return out
            if out.status == "redraft":  # nobody is there to write it again
                self._refuse(a, key, "", out.reason)
                self.store.notice(session_id, f"not sent, please look: {a.kind} for {a.person_id or a.lead_id}: {out.reason}", key)
            return out

    def owner_edit(self, session_id: str, approval_id: str, changed: dict[str, Any]) -> bool:
        """The owner approved it with other words. The approval now covers the edited version, and the edit is remembered."""
        rows = self.store.run("SELECT action_key FROM approvals WHERE session_id=? AND approval_id=? AND used_at IS NULL",
                              session_id, approval_id)
        row = self._row(session_id, rows[0][0]) if rows else None
        if row is None or row["state"] != "waiting" or row["kind"] != "send_message":
            return False
        a = _action(row)
        before = {k: a.args.get(k) for k in ("subject", "body")}
        a.args = {**{k: v for k, v in a.args.items() if k not in ("template_id", "slots")},
                  **{k: str(v) for k, v in changed.items() if k in before}}
        with self.store.tx():
            self._put(a, row["key"], "waiting", row["reason"])
            self.store.run("UPDATE approvals SET print=? WHERE session_id=? AND approval_id=?", fingerprint(a), session_id,
                           approval_id)
            self.memory.write(session_id, "business", "owner", "owner_edit", json.dumps(
                {"we_wrote": before, "the_owner_sent": {k: a.args.get(k) for k in before}}, ensure_ascii=False), source="owner",
                source_ref=approval_id)
        return True

    def owner_no(self, session_id: str, approval_id: str, note: str) -> None:
        """The owner said no to a message of ours. Kept with the reason, so that later drafts do not repeat it."""
        rows = self.store.run("SELECT action_key FROM approvals WHERE session_id=? AND approval_id=?", session_id, approval_id)
        row = self._row(session_id, rows[0][0]) if rows else None
        if row is None or row["kind"] != "send_message" or self.store.run("SELECT 1 FROM memory WHERE session_id=? AND kind='owner_no' AND source_ref=?",
                                                                         session_id, approval_id):
            return
        self.memory.write(session_id, "business", "owner", "owner_no", json.dumps(
            {"we_wanted_to_send": str(_action(row).args.get("body") or "")[:400], "the_owner_said_no": note or "no reason given"}, ensure_ascii=False),
            source="owner", source_ref=approval_id)

    async def _settle(self, a: Action, key: str, row: dict[str, Any] | None) -> bool:
        """Ask the service whether a half-done action happened. If so, record it. That is reading, not acting."""
        service = self.services.get(a.session_id)
        if service is None or row is None or not row["sent"] or not (service.can_look_up or a.kind == "place_order"):
            return False
        try:
            if service.can_look_up:
                found = await service.find(a.kind, row["service_key"], json.loads(row["sent"]))
            else:  # an order can be looked up by its own number
                order = await service.order(str(json.loads(row["sent"]).get("order_id")))
                found = Receipt(order, replayed=True) if order else None
        except ServiceDown:
            return False
        if found is None:
            return False
        sent = Rendered(json.loads(row["sent"]), entries=json.loads(row["entries"] or "{}"))
        self._finish(a, key, sent, found)
        self._end(a, key, "", Outcome("done", "found at the service after an interruption", found.response), sent)
        return True

    # -- the record ---------------------------------------------------------------------------------
    def _row(self, session_id: str, key: str) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT * FROM outbox WHERE session_id=? AND key=?", session_id, key)
        return rows[0] if rows else None

    def _put(self, a: Action, key: str, state: str, reason: str) -> None:
        self.store.run(
            "INSERT INTO outbox(session_id, key, kind, state, action, reason, person_id, lead_id, product_id, purpose, virtual_at, "
            "at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id, key) DO UPDATE SET state=excluded.state, "
            "action=excluded.action, reason=excluded.reason, purpose=excluded.purpose, person_id=excluded.person_id "
            "WHERE outbox.state<>'done'", a.session_id, key, a.kind, state, json.dumps(a.saved()), reason, a.person_id,
            a.lead_id, a.product_id, a.purpose, self.store.now(a.session_id), time.time())

    def _hold(self, a: Action, key: str) -> None:
        """Keep it for after the stop. A row that is half done stays half done, so the service is still asked first."""
        row = self._row(a.session_id, key)
        if row is None or row["state"] not in ("done", "sending", "waiting"):
            self._put(a, key, "held", "stopped")

    def _refuse(self, a: Action, key: str, tier: str, why: str) -> Outcome:
        self._put(a, key, "refused", why)
        return self._end(a, key, tier, Outcome("refused", why))

    def _start(self, a: Action, key: str, ready: Rendered) -> str:
        """The note before the call. The service's key changes only after it refused the last one (a refusal is remembered
        under its key), never after an outage."""
        with self.store.tx():
            self._put(a, key, "sending", "")
            refusals = self.store.run("SELECT refusals FROM outbox WHERE session_id=? AND key=?", a.session_id, key)[0][0]
            service_key = key + (f"#{refusals}" if refusals else "")
            self.store.run("UPDATE outbox SET sent=?, service_key=?, entries=?, tries=tries+1 WHERE session_id=? AND key=?",
                           json.dumps(self._service_args(a, ready)), service_key, json.dumps(ready.entries), a.session_id, key)
        return service_key

    @staticmethod
    def _order_id(a: Action) -> str:
        return policy.action_key(a).replace(":", "-")

    def _about_id(self, a: Action) -> str:
        """The id under which the owner's side can know what a request is about: the mail in which they asked. Our order has no
        place there before his yes, so its id, which we make ourselves, is only the second choice."""
        event = self.store.event(a.session_id, a.trigger) if a.trigger else None
        return a.trigger if event and event["kind"] == "mail.received" else self._order_id(a)

    def _service_args(self, a: Action, ready: Rendered) -> dict[str, Any]:
        args = {k: v for k, v in ready.args.items() if k != "commitments"}
        args.update({k: v for k, v in (("lead_id", a.lead_id), ("person_id", a.person_id), ("product_id", a.product_id)) if v})
        if a.kind == "place_order":
            args["order_id"] = self._order_id(a)
            product = self.registry.find(a.session_id, "product", str(a.product_id))
            args["channel"] = product.body["delivery"]["channel"] if product else ""  # how this product is delivered is its entry's to say
        if a.approval_id:
            args["approval_id"] = a.approval_id
        return args

    def _finish(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        """Everything that is true once the action happened, saved in one step."""
        sid, now = a.session_id, self.store.now(a.session_id)
        with self.store.tx():
            self.store.run("UPDATE outbox SET state='done', reason='', receipt=?, virtual_at=?, at=? WHERE session_id=? AND key=?",
                           json.dumps(receipt.response), now, time.time(), sid, key)
            if a.approval_id:
                self.store.run("UPDATE approvals SET used_at=? WHERE session_id=? AND approval_id=?", now, sid, a.approval_id)
            effect: Callable[..., None] | None = getattr(self, f"_after_{a.kind}", None)
            if effect:
                effect(a, key, ready, receipt)

    def _after_send_message(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        # A promise the guard would not let us write is not one we made, whatever the draft lists (a prospect may claim it).
        # Nor is one the mail does not hold: a later run would take it for a debt, or for an answer of theirs that we missed.
        body = ready.args.get("body", "").lower()
        listed = [str(c) for c in a.args.get("commitments") or [] if str(c).strip() and not text_problem(str(c)) and _said_in(str(c), body)]
        for text in [*listed, *(p for p in self.memory.promises_in(ready.args.get("body", "")) if p not in listed)]:
            self.memory.promise(a.session_id, str(a.person_id), a.lead_id, text, key)
        lead = self.pipeline.lead(a.session_id, a.lead_id)
        if lead and lead["stage"] == "new":
            self.pipeline.set(a.session_id, str(a.lead_id), stage="contacted", reason=f"message to {a.person_id}")
        if a.purpose in ("first", "follow_up"):
            wait = self.policy.limits(a).get("min_days_between", 3) * DAY
            self.pipeline.set(a.session_id, str(a.lead_id), next_due=self.store.now(a.session_id) + wait, due_person=a.person_id)

    def _after_book_call(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        settled = (self.pipeline.lead(a.session_id, a.lead_id) or {}).get("stage") == "pilot_ordered"  # an order says more
        self.pipeline.set(a.session_id, str(a.lead_id), next_due=None, **({} if settled else {
            "stage": "call_booked", "reason": f"call booked: {a.args.get('slot')}"}))

    def _after_place_order(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        self.pipeline.set(a.session_id, str(a.lead_id), stage="pilot_ordered", reason="pilot ordered", next_due=None,
                          order_id=ready.args.get("order_id") or receipt.response.get("order_id") or key.replace(":", "-"),
                          order_state=str(receipt.response.get("status") or "sent"), product_id=a.product_id)

    def _after_quote(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        if (self.pipeline.lead(a.session_id, a.lead_id) or {}).get("stage") in ("new", "contacted", "qualified"):
            self.pipeline.set(a.session_id, str(a.lead_id), stage="proposal_sent", reason="price quoted")

    def _after_offer_discount(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        """The owner said yes to this lead, this offer and this percentage: now, and only now, it can be written. The yes is
        an approval we asked for, or a written decision that the service itself found (its answer names the approval)."""
        held, approval_id = self._approval_row(a), str(receipt.response.get("approval_id") or a.approval_id)
        assert a.product_id and approval_id != "None"
        valid = self.registry.owner(a.session_id).body["approvals"]["valid_days"] * DAY
        self.registry.add_discount(a.session_id, a.product_id, {
            "id": re.sub(r"[^a-z0-9_-]", "-", approval_id.lower()), "offer": a.args["offer"], "lead_id": str(a.lead_id),
            "percent": a.args["percent"], "price_cents": held["amount"] if held else ready.amount, "approval_id": approval_id,
            **({} if held else {"follows_price": True}),  # a written decision names a percentage, a yes of the owner's an amount
            "expires_at": held["expires_at"] if held else self.store.now(a.session_id) + valid})

    def _after_use_template(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        self.registry.approve_template(a.session_id, str(a.product_id), str(a.args["template_id"]), str(a.args["words"]), str(a.approval_id))

    def _after_hand_over(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        self.pipeline.set(a.session_id, str(a.lead_id), stage="handed_to_owner", crm_stage="handed_to_owner",
                          reason=str(a.args["reason"]), next_due=None)

    def _after_update_lead(self, a: Action, key: str, ready: Rendered, receipt: Receipt) -> None:
        self.pipeline.set(a.session_id, str(a.lead_id), stage=a.args["stage"], crm_stage=a.args["stage"],
                          reason=str(a.args["reason"]))

    def _end(self, a: Action, key: str, tier: str, out: Outcome, ready: Rendered | None = None) -> Outcome:
        out.key = key
        agent = self.registry.find(a.session_id, "agent", a.agent) if a.agent else None
        self.tracer.write(a.session_id, step="action", outcome=out.status, reason=out.reason, trigger=a.trigger,
                          agent=a.agent or a.source, agent_version=agent.hash if agent else "", run_id=a.run_id, tier=tier,
                          action={"kind": a.kind, "action_key": key, "purpose": a.purpose, "source": a.source, "lead_id": a.lead_id,
                                  "person_id": a.person_id, "product_id": a.product_id, "approval_id": a.approval_id,
                                  "entries": ready.entries if ready else {}, "claims": ready.claims if ready else [],
                                  "amount_cents": ready.amount if ready else 0})
        return out


def _rejected(exc: Rejected) -> Outcome:
    return Outcome("redraft", exc.reason, code="price_held" if isinstance(exc, PriceHeld) else "")


def _said_in(promise: str, body: str) -> bool:
    """At least half of the promise's longer words stand in the mail, by their beginnings."""
    words = {w[:5] for w in re.findall(r"[a-z]{4,}", promise.lower())} - {"will", "your", "with", "them", "this", "that"}
    return bool(words) and 2 * sum(bool(re.search(rf"\b{w}", body)) for w in words) >= len(words)


def _another_order(a: Action, row: dict[str, Any]) -> bool:
    """They want something else than the order that waits for the owner: another offer or another week. Other words for the same
    wish are the same order."""
    def wish(args: dict[str, Any]) -> tuple[str, str]:
        return str(args.get("offer")), re.sub(r"\D", "", str(args.get("start_week") or ""))

    return a.kind == "place_order" and wish(a.args) != wish(_action(row).args)


def price_tag(registry: Registry, a: Action, offer: str) -> str:
    """The tag that writes what this lead pays for an offer today: their lower price when the owner allowed one."""
    product = registry.find(a.session_id, "product", str(a.product_id))
    deal = next((d["id"] for d in (product.body.get("approved_discounts", []) if product else []) if (d["lead_id"], d["offer"]) == (a.lead_id, offer)
                 and d["expires_at"] > registry.store.now(a.session_id)), None)
    return f"{{discount:{deal}}}" if deal else f"{{price:{offer}}}"


def _action(row: dict[str, Any]) -> Action:
    return Action(**json.loads(row["action"]))
