"""What an action is, which tier it falls under, and the owner's numbers. Plain code: no model, no waiting.

Tier = the stricter of what the owner's entry says and what the agent's record says. A kind the owner did not mention waits
for approval; a tool that is not in the agent's record is never allowed.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from opagent.pipeline import CLOSED, STAGES, Pipeline
from opagent.registry import TIERS, Entry, EntryError, Registry
from opagent.store import DAY, Store

# Every kind of outside action and the arguments it takes. Anything else an agent adds is refused, so an amount, a "cc" or
# a price cannot be slipped in: prices are always filled in by the guard.
KINDS: dict[str, set[str]] = {
    "send_message": {"subject", "body", "template_id", "slots", "commitments"},
    "book_call": {"slot"},
    "update_lead": {"stage", "reason"},
    "hand_over": {"reason"},
    "record_opt_out": {"reason"},
    "record_inbound_contact": {"note"},
    "quote": {"offer", "discount_id"},
    "offer_discount": {"offer", "percent", "reason"},
    "place_order": {"offer", "request_text", "start_week", "discount_id"},
    "request_approval": {"subject", "amount_cents", "reason"},
    "post_to_owner": {"text"},
    "ask_person": {"question"},
    "apply_owner_policy": {"min_price_cents", "min_free_company_size"},
    "publish_post": {"claims"},
    "use_template": {"template_id", "words"},
}
NO_CONTACT = "the owner does not want them contacted"
PAUSED = "a pilot is running and there is room for no other: outreach for this product is paused"
HIGHER_IS_STRICTER = {"min_days_between", "earliest_start_week", "approval_below_size", "days_before_colleague"}
CONTACTS = {"send_message", "book_call", "ask_person"}  # kinds that reach a person
# Keeping an opt-out, asking or telling the owner, and passing on the owner's own change never wait for a yes.
FREE = {"record_opt_out", "request_approval", "post_to_owner", "apply_owner_policy"}
SOURCES = re.compile(r"(agent|executor|follow_up|heartbeat|owner_event|owner_approval|opt_out_rule|gate)(:.+)?")
PURPOSES = ("first", "follow_up", "reply", "update")


@dataclass
class Action:
    """One thing to do in the outside world. ``source`` says who asked for it; without one it is refused."""

    kind: str
    session_id: str
    source: str
    trigger: str = ""  # the event or due item that caused it; part of the key, so a repeat is recognised
    lead_id: str | None = None
    person_id: str | None = None
    product_id: str | None = None
    agent: str | None = None  # the agent's id; None for code (heartbeat, opt-out rule)
    purpose: str = ""  # send_message only: first, follow_up, reply, update
    in_reply_to: str | None = None  # send_message only: the event id of the mail it answers
    args: dict[str, Any] = field(default_factory=dict)
    approval_id: str | None = None
    run_id: str | None = None

    def saved(self) -> dict[str, Any]:
        return asdict(self)


def _amounts(text: str) -> set[int]:
    """Every amount in a text, in cents."""
    found = {float(n.replace(",", "")) for n in re.findall(r"(?<![\w.,])[$\u20ac\u00a3]?\s?(\d[\d,]*(?:\.\d\d)?)(?![\d])", text)}
    return {round(n * 100) for n in found}


def _short(text: Any) -> str:
    return hashlib.sha256(json.dumps(text, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def action_key(a: Action) -> str:
    """The name of this piece of work. The same work always gets the same key, whatever words a model chose for it:
    one first message per person, one answer per mail, one order per lead and product."""
    x = a.args
    key = {
        "place_order": f"order:{a.lead_id}:{a.product_id}",
        "record_opt_out": f"optout:{a.person_id}",
        "record_inbound_contact": f"inbound:{a.person_id}",  # that they came to us on their own is one fact, however often they write
        "offer_discount": f"discount:{a.lead_id}:{a.product_id}:{x.get('offer')}:{x.get('percent')}",
        "update_lead": f"stage:{a.lead_id}:{x.get('stage')}:{a.trigger}",
        "hand_over": f"handover:{a.lead_id}:{a.trigger}",
        "quote": f"quote:{a.lead_id}:{a.product_id}:{x.get('offer')}:{a.trigger}",
        "ask_person": f"ask:{a.person_id}:{_short(x.get('question'))}",
        "post_to_owner": f"post:{a.trigger}:{_short(x.get('text'))}",
        "use_template": f"template:{a.product_id}:{x.get('template_id')}:{_short(x.get('words'))}",
    }.get(a.kind)
    if a.kind == "send_message" and a.purpose == "first":
        key = f"first:{a.person_id}"
    key = key or f"{a.kind}:{a.person_id or a.lead_id}:{a.trigger}"
    return key if len(key) <= 150 else f"{a.kind}:{_short(key)}"


def fingerprint(a: Action) -> str:
    """What an approval is for: this kind, person, lead, product and these exact arguments."""
    return _short([a.kind, a.lead_id, a.person_id, a.product_id, a.purpose, a.args])


class Policy:
    def __init__(self, store: Store, registry: Registry, pipeline: Pipeline) -> None:
        self.store, self.registry, self.pipeline = store, registry, pipeline

    # -- is it a well-formed request? ----------------------------------------------------------------
    def shape_problem(self, a: Action) -> str | None:
        if a.kind not in KINDS:
            return f"there is no action {a.kind!r}"
        extra = set(a.args) - KINDS[a.kind]
        if extra:
            return f"{a.kind} does not take {sorted(extra)}; prices and addresses are filled in by the system"
        if a.source.startswith("agent") and not a.agent:
            return "an agent's action must name the agent, so its tiers can be checked"
        if a.kind == "apply_owner_policy" and not a.source.startswith("owner_event:"):
            return "only an event from the owner changes the owner's policy"
        if a.kind == "request_approval" and not a.source.startswith("gate:"):
            return "only the gate asks for approvals, for an action it holds"
        needs_lead = a.kind not in ("request_approval", "post_to_owner", "ask_person", "apply_owner_policy", "publish_post", "use_template")
        if a.kind == "publish_post" and not a.source.startswith("heartbeat"):
            return "public posts are made by code from the owner's own sentences, by nobody else"
        if a.kind == "use_template" and not (a.source.startswith("heartbeat") or a.source.startswith("owner_approval")):
            return "templates come from the product's entry, and only code asks the owner for them"
        if needs_lead and self.pipeline.lead(a.session_id, a.lead_id) is None:
            return f"unknown lead {a.lead_id!r}"
        if a.kind in CONTACTS or a.kind in ("record_opt_out", "record_inbound_contact"):
            person = self.pipeline.person(a.session_id, a.person_id)
            if person is None:
                return f"unknown person {a.person_id!r}: only people in the pipeline can be reached"
            if (needs_lead or person["side"] == "prospect") and person["lead_id"] != a.lead_id:
                return f"{a.person_id} does not belong to lead {a.lead_id}"
            if person["side"] == "prospect" and not a.lead_id:
                return f"{a.person_id} belongs to no lead"
        if a.kind == "send_message" and a.purpose not in PURPOSES:
            return f"a message needs a purpose, one of {', '.join(PURPOSES)}"
        if a.kind not in ("place_order", "record_opt_out", "ask_person", "offer_discount") and not a.trigger:
            return "no trigger: a repeat of this action could not be recognised"
        if a.kind in ("hand_over", "update_lead", "record_opt_out") and not str(a.args.get("reason") or "").strip():
            return f"{a.kind} needs a reason"
        return None

    # -- may this person be reached? -----------------------------------------------------------------
    def contact_problem(self, a: Action) -> str | None:
        """Opt-outs are per person. At a company where somebody opted out, we only answer people who wrote to us."""
        if a.kind not in CONTACTS or (self.pipeline.person(a.session_id, a.person_id) or {}).get("side") != "prospect":
            return None
        assert a.person_id is not None
        if self.pipeline.opted_out(a.session_id, a.person_id):
            return f"{a.person_id} asked to be left alone"
        if self.pipeline.company_opt_out(a.session_id, a.person_id):
            if self.pipeline.last_mail_from(a.session_id, a.person_id) is None:
                return "somebody at this company opted out, and this person never wrote to us"
            if a.kind == "send_message" and a.purpose not in ("reply", "update"):
                return "somebody at this company opted out: we only answer colleagues who write to us"
        return None

    def answers_mail(self, a: Action) -> bool:
        """A real reply: it names a mail we hold, from this very person."""
        event = self.store.event(a.session_id, a.in_reply_to) if a.in_reply_to else None
        return bool(event and event["kind"] == "mail.received" and event["person_id"] == a.person_id)

    # -- the tier ------------------------------------------------------------------------------------
    def tier_name(self, a: Action) -> str:
        """The line of the owner's policy that covers this action."""
        if a.kind == "ask_person" and (self.pipeline.person(a.session_id, a.person_id) or {}).get("side") == "prospect":
            return "send_new_text"  # a question to a prospect is a message in our own words
        if a.kind != "send_message":
            return a.kind
        if a.purpose == "reply" and self.answers_mail(a):
            return "reply"
        lead = self.pipeline.lead(a.session_id, a.lead_id) or {}
        if a.purpose == "update" and lead.get("order_id"):
            return "customer_update"
        if a.args.get("template_id") and self.template(a, approved=True):
            return "send_template"
        return "send_new_text"

    def template(self, a: Action, approved: bool = False) -> dict[str, Any] | None:
        if not a.product_id or not a.args.get("template_id"):
            return None
        try:
            entry = self.registry.get(a.session_id, "product", a.product_id)
        except EntryError:
            return None
        return next((t for t in entry.body.get("templates", []) if t["id"] == a.args["template_id"]
                     and (t["status"] == "approved" or not approved)), None)

    def tier(self, a: Action, owner: Entry) -> str:
        name = self.tier_name(a)
        tiers = ["act" if a.kind in FREE else owner.body["policy"].get(name, "approve")]
        if self.needs_yes(a, name):
            tiers.append("approve")
        if a.agent:
            tiers.append(self.registry.get(a.session_id, "agent", a.agent).body["tools"].get(a.kind, "never"))
        worst = max(tiers, key=TIERS.__getitem__)
        return "act" if worst == "as_owner" else worst

    def needs_yes(self, a: Action, name: str) -> bool:
        """A rule of the owner's that makes this one action wait, whatever the general policy says."""
        if a.kind == "send_message" and a.purpose in ("first", "follow_up"):
            limits = self.limits(a)
            return bool(name == "send_new_text" and limits.get("first_messages_need_approval")
                        or limits.get("size_rule_covers_outreach") and self._too_small(a, limits))
        return a.kind == "place_order" and self.order_needs_yes(a) is not None

    def _too_small(self, a: Action, limits: dict[str, Any]) -> bool:
        lead, small = self.pipeline.lead(a.session_id, a.lead_id) or {}, limits.get("approval_below_size")
        return bool(small and (lead.get("size") is None or lead["size"] < small))

    def order_needs_yes(self, a: Action) -> str | None:
        """The limit that makes an order of this lead wait for the owner, or None."""
        limits = self.limits(a)
        if limits.get("orders_need_approval"):
            return "orders_need_approval"
        if a.lead_id in limits.get("approval_for", ()):
            return "approval_for"
        return "approval_below_size" if self._too_small(a, limits) else None

    def why_yes(self, a: Action) -> str:
        """For the owner: which rule of theirs makes this wait. Without it a request at list price looks as if nobody had to ask."""
        limits, limit = self.limits(a), None
        if a.kind == "place_order":
            limit = self.order_needs_yes(a)
        elif a.kind == "send_message" and self.needs_yes(a, self.tier_name(a)):
            limit = "first_messages_need_approval" if limits.get("first_messages_need_approval") else "approval_below_size"
        if limit is None:
            return ""
        rules = sorted((r for r in self.registry.rules_for(a.session_id, a.agent, a.product_id) if (r.body.get("limits") or {}).get(limit)),
                       key=lambda r: r.effective if r.body.get("sets") else -1.0)
        lead = self.pipeline.lead(a.session_id, a.lead_id) or {}
        who = f"{lead.get('company') or a.lead_id} has {lead['size']} people" if lead.get("size") is not None else \
            f"the size of {lead.get('company') or a.lead_id} is not known"
        return (f"This is an exception for you to decide: your rule asks for your written approval first. The rule: \"{rules[-1].body['text'][:500]}\" "
                if rules else "Your rules ask for your written approval first. ") + (f"({who}.) " if limit == "approval_below_size" else "")

    def exception(self, a: Action) -> str:
        """The first words of the request's subject, when this one company needs a yes that others do not. An owner who reads
        only the subject must not take it for an ordinary order."""
        limit = self.order_needs_yes(a) if a.kind == "place_order" else None
        if limit not in ("approval_below_size", "approval_for"):
            return ""
        lead = self.pipeline.lead(a.session_id, a.lead_id) or {}
        name = lead.get("company") or a.lead_id
        if limit == "approval_for":
            return f"Exception to your rule on {name}: "
        size = f"{lead['size']} people" if lead.get("size") is not None else "size not known"
        return f"Exception to your rule on small companies, {name} ({size}): "

    # -- the owner's numbers and the honest-record checks --------------------------------------------
    def limits(self, a: Action) -> dict[str, Any]:
        """The numbers of every rule that applies, the strictest of each. A rule the owner changed while we worked replaces
        the numbers of older rules, also when it is less strict: it is the owner's newest word."""
        out: dict[str, Any] = {}
        # changes last, in the order the owner made them, however they reached us
        rules = sorted(self.registry.rules_for(a.session_id, a.agent, a.product_id), key=lambda r: r.effective if r.body.get("sets") else -1.0)
        for rule in rules:
            for name, value in (rule.body.get("limits") or {}).items():
                if rule.body.get("sets"):
                    out[name] = value
                elif isinstance(value, list):
                    out[name] = [*out.get(name, []), *(v for v in value if v not in out.get(name, []))]
                elif name in HIGHER_IS_STRICTER:
                    out[name] = max(value, out.get(name, value))
                elif isinstance(value, bool):
                    out[name] = value or out.get(name, False)
                else:
                    out[name] = min(value, out.get(name, value))
        return out

    def rule_problem(self, a: Action) -> str | None:
        limits, sid = self.limits(a), a.session_id
        if a.kind in ("place_order", "quote", "offer_discount") and self.pipeline.opted_out(sid, a.person_id):
            return f"{a.person_id} asked to be left alone"
        if a.kind == "place_order" and a.source.startswith("owner_approval") and \
                (self.pipeline.lead(sid, a.lead_id) or {}).get("stage") in ("declined", "closed_lost", "opted_out"):
            return "they changed their mind while it waited for the owner"
        if a.kind in ("send_message", "book_call", "quote", "place_order") and \
                {a.lead_id, a.person_id} & set(limits.get("no_contact", ())):
            return NO_CONTACT
        if a.kind == "quote" and self.order_needs_yes(a) and not self.store.run(
                "SELECT 1 FROM approvals WHERE session_id=? AND lead_id=? AND action_key LIKE 'order:%' AND status='approved'", sid, a.lead_id):
            return ("a quote offers them the order, and the owner's written yes comes before that for this company. If they want to order, use "
                    "place_order: it asks the owner. The mail may name the list price with its tag, and says that the owner has to agree first")
        if a.kind == "send_message" and a.purpose in ("first", "follow_up"):
            if limits.get("pause_outreach_at_capacity") and self.at_capacity(a):
                return PAUSED
        if a.kind == "send_message" and a.purpose == "first" and self.pipeline.last_mail_from(sid, str(a.person_id)):
            return "they wrote to us already: answer that, no first message"
        if a.kind == "send_message" and a.purpose == "first" and limits.get("days_before_colleague"):
            since = self.store.now(sid) - limits["days_before_colleague"] * DAY
            if self.store.run("SELECT 1 FROM outbox o JOIN pipeline l ON l.session_id=o.session_id AND l.lead_id=o.lead_id WHERE o.session_id=? AND "
                              "lower(trim(l.company))=(SELECT lower(trim(company)) FROM pipeline WHERE session_id=? AND lead_id=?) AND "
                              "o.person_id<>? AND o.kind='send_message' AND o.state='done' AND o.virtual_at>?", sid, sid, a.lead_id, a.person_id,
                              since):  # the same company may stand in the CRM under several leads
                return "somebody else at this company heard from us a few days ago: one person at a time"
        if a.kind == "send_message" and a.purpose == "follow_up":
            assert a.person_id is not None
            lead = self.pipeline.lead(sid, a.lead_id) or {}
            if lead.get("stage") in CLOSED:
                return f"no follow-up: this lead is {lead['stage']}"
            sent, mail = self.pipeline.messages_to(sid, a.person_id), self.pipeline.last_mail_from(sid, a.person_id)
            if not sent:
                return "there is no earlier message to follow up"
            if mail and limits.get("stop_follow_ups_after_reply"):
                return "they replied: the conversation answers, no automated follow-up"
            if limits.get("stop_follow_ups_after_reply") and any(self.pipeline.last_mail_from(sid, p["person_id"]) for p in self.pipeline.people(
                    sid, str(a.lead_id)) if p["person_id"] != a.person_id):
                return "somebody else at this company is talking to us, or asked us to stop: no automated follow-up to a colleague"
            done = [m for m in sent if m["purpose"] == "follow_up"]
            if len(done) >= limits.get("max_follow_ups", 1_000):
                return f"{len(done)} follow-ups were sent, the most the owner allows"
            if self.store.now(sid) - sent[-1]["virtual_at"] < limits.get("min_days_between", 0) * DAY:
                return f"the last message is less than {limits['min_days_between']} days old"
        if a.kind == "place_order" and self.at_capacity(a):
            return ("the product has no room for another pilot now: all places are taken. Order nothing. Tell them the place is taken at the moment, "
                    "and hand_over with the week they want, so that the owner can offer the next free one")
        if a.kind == "place_order" and self.store.run("SELECT 1 FROM outbox WHERE session_id=? AND lead_id=? AND kind='offer_discount' AND "
                                                      "state IN ('sending', 'waiting', 'held')", sid, a.lead_id):
            return "their lower price is not decided yet: order when it is, or it would be at the wrong price"
        if a.kind == "place_order":
            return self.start_problem(a, limits)
        if a.kind == "offer_discount" and "max_discount_percent" in limits and \
                isinstance(a.args.get("percent"), int) and a.args["percent"] > limits["max_discount_percent"]:
            return f"the owner allows no discount above {limits['max_discount_percent']} percent: say the price stands, or hand over"
        if a.kind == "book_call" and (booked := self.store.run("SELECT json_extract(action, '$.args.slot') FROM outbox WHERE session_id=? AND lead_id=? AND "
                                                               "kind='book_call' AND state='done' AND key<>?", sid, a.lead_id, action_key(a))):
            return (f"a call with this company is booked already ({booked[0][0]}). If they want another time, hand_over with the time they want, "
                    "and tell them that the owner moves it")
        if a.kind == "update_lead":
            return self.stage_problem(a)
        return None

    def price_known(self, a: Action, offer_id: str) -> int | None:
        """What this offer costs as far as the buyer knew when they said yes, in cents. Their yes is the mail this order comes from.
        They know the price they name themselves; else the one we last gave them (or a colleague) before that mail; else the one
        in force when it came. Something we wrote after their mail is not something they agreed to."""
        sid = a.session_id
        event = self.store.event(sid, a.trigger)
        if event is None or event["kind"] != "mail.received":
            rows = self.store.rows("SELECT * FROM events WHERE session_id=? AND person_id=? AND kind='mail.received' ORDER BY rowid DESC LIMIT 1", sid,
                                   a.person_id)
            event = {**rows[0], "payload": json.loads(rows[0]["payload"])} if rows else None
        product = self.registry.find(sid, "product", str(a.product_id), latest=True)
        prices = self.registry.prices(sid, str(a.product_id), offer_id)
        if event is None or product is None or not prices:
            return None
        deals = {d["price_cents"] for d in product.body.get("approved_discounts", []) if d["lead_id"] == a.lead_id and d["offer"] == offer_id}
        deals |= {c * (100 - d["percent"]) // 100 for d in product.body.get("approved_discounts", []) if d["lead_id"] == a.lead_id for _, _, c in prices}
        ever = {c for _, _, c in prices} | deals
        named = _amounts(f"{event['payload'].get('subject') or ''} {event['payload'].get('body') or ''}") & ever
        if named:
            return max(named)
        for person in (a.person_id, None):  # this person first, then anybody at the company
            for m in reversed(self.store.rows("SELECT sent FROM outbox WHERE session_id=? AND lead_id=? AND (? IS NULL OR person_id=?) AND "
                                              "kind='send_message' AND state='done' AND at<=? ORDER BY at, rowid", sid, a.lead_id, person, person,
                                              event["at"])):
                told = _amounts(json.loads(m["sent"]).get("body", "")) & ever
                if told:
                    return min(told)
        then = [c for start, saved, c in prices if start <= event["virtual_at"] and saved <= event["at"]]
        return then[-1] if then else prices[0][2]

    @staticmethod
    def start_problem(a: Action, limits: dict[str, Any]) -> str | None:
        week = re.fullmatch(r"\s*(?:week)?[\s_-]*(\d{1,2})\s*", str(a.args.get("start_week") or ""), re.I)
        if week is None:
            return "start_week must look like week-3: ask them when they want to start"
        n, first = int(week[1]), limits.get("earliest_start_week", 0)
        if n < first or n in limits.get("blocked_start_weeks", ()):
            free = next(i for i in range(max(n, first), 200) if i not in limits.get("blocked_start_weeks", ()))
            return f"the owner starts no pilot in week-{n}. The first week that is free: week-{free}. Tell them, and order when they agree"
        return None

    def at_capacity(self, a: Action) -> bool:
        if not a.product_id:
            return False
        entry = self.registry.find(a.session_id, "product", a.product_id)
        rooms = [entry.body["capacity"]["pilots_at_once"] if entry else None, self.limits(a).get("pilots_at_once")]
        room = min((r for r in rooms if r is not None), default=None)
        running = [x for x in self.pipeline.leads(a.session_id) if x["product_id"] == a.product_id and x["order_id"]
                   and x["order_state"] not in ("live", "failed", "delivered", "done", "cancelled") and x["lead_id"] != a.lead_id]
        return room is not None and len(running) >= room

    def stage_problem(self, a: Action) -> str | None:
        """A stage that says something happened needs the record that it did. No mail can talk us into one."""
        stage = a.args.get("stage")
        if stage not in STAGES:
            return f"unknown stage {stage!r}: use one of {', '.join(STAGES)}"
        now = (self.pipeline.lead(a.session_id, a.lead_id) or {}).get("stage")
        if a.agent and now in ("call_booked", "pilot_ordered") and stage in ("new", "contacted", "qualified", "proposal_sent"):
            return f"the lead is at {now} already"
        need = {"call_booked": "book_call", "pilot_ordered": "place_order", "proposal_sent": "quote"}.get(str(stage))
        if need and not self.store.run("SELECT 1 FROM outbox WHERE session_id=? AND lead_id=? AND kind=? AND state='done'",
                                       a.session_id, a.lead_id, need):
            return f"stage {stage} needs a finished {need}"
        if stage == "opted_out" and not any(self.pipeline.opted_out(a.session_id, p["person_id"])
                                            for p in self.pipeline.people(a.session_id, a.lead_id)):
            return "nobody at this lead opted out"
        return None
