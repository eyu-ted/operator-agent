"""What an agent sees. The recipe in its record names the parts and their sizes; this file fills them.

    who for      only the person and the lead of this task. No part can fetch another prospect, whatever the recipe says.
    how much     each part has a size, the whole has a budget. A part marked must_keep is never cut: if it does not fit, the
                 work goes to the owner instead of going on without it.
    whose words  anything a prospect wrote, and every note made from it, stands inside <prospect_text>. It cannot close
                 that mark itself.
    the record   a manifest of every part with its size, its registry versions and what was cut. It goes into the trace.

Long conversations are compacted: older messages become a summary, the newest stay whole. What we promised is not part of
the conversation text: it comes from the commitments table, in full, every time.

Sizes are estimates (4 characters a token). The trace also holds the model's own count for the same call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opagent import clock
from opagent.guard import money
from opagent.memory import Memory
from opagent.pipeline import Pipeline
from opagent.registry import Entry, Registry
from opagent.store import Store

Summarise = Callable[[str], Awaitable[str]]


def size(text: str) -> int:
    return (len(text) + 3) // 4


def quote(text: str, who: str, ref: str) -> str:
    """A prospect's words as data. "<" is written differently inside, so the text cannot end the quote."""
    safe = text.replace("&", "&amp;").replace("<", "&lt;")
    return f'<prospect_text from="{label(who)}" ref="{label(ref)}">\n{safe}\n</prospect_text>'


def label(text: Any) -> str:
    """An id, name or company as one short line that cannot open or close a mark."""
    return re.sub(r"[^\w .,&'@:#+/()-]", "", " ".join(str(text).split()))[:80]


class ContextTooBig(RuntimeError):
    """A part that may not be cut does not fit."""


@dataclass
class Task:
    """One piece of work for one agent."""

    session_id: str
    agent: str
    trigger: str  # the event id or due item; the same trigger is the same work
    trigger_kind: str
    lead_id: str | None = None
    person_id: str | None = None
    event_id: str | None = None  # the mail to answer
    note: str = ""


@dataclass
class Context:
    text: str
    manifest: dict[str, Any]


@dataclass
class Part:
    text: str = ""
    entries: list[str] = field(default_factory=list)
    prospect: bool = False


def _about(m: dict[str, Any]) -> str:
    """ "budget: " in front of a fact about the budget."""
    return f"{m['kind'][5:]}: " if m["kind"].startswith("fact:") else ""


class ContextBuilder:
    def __init__(self, store: Store, registry: Registry, summarise: Summarise | None = None) -> None:
        self.store, self.registry, self.summarise = store, registry, summarise
        self.memory, self.pipeline = Memory(store), Pipeline(store)

    async def build(self, record: Entry, task: Task) -> Context:
        recipe, out, listed = record.body["context"], [], []
        total, tainted = 0, False
        wanted = sorted(enumerate(recipe["parts"]), key=lambda x: not x[1].get("must_keep"))  # what must stay comes first
        texts: dict[int, str] = {}
        for i, spec in wanted:
            name = spec["source"]
            if name == "thread":
                part = await self._thread(record, task, spec["max_tokens"])
            else:
                part = getattr(self, f"_{name}")(record, task)
            if not part.text:
                continue
            text, cut = f"<{name}>\n{part.text}\n</{name}>", False
            room = min(spec["max_tokens"], recipe["budget_tokens"] - total)
            if size(text) > room:
                if spec.get("must_keep"):
                    raise ContextTooBig(f"{name} needs {size(text)} tokens and may not be cut; there is room for {room}")
                text, cut = self._cut(part.text, name, room), True
            if not text:
                listed.append({"source": name, "tokens": 0, "left_out": True})
                continue
            texts[i], total, tainted = text, total + size(text), tainted or part.prospect
            listed.append({"source": name, "tokens": size(text), "allowed": spec["max_tokens"], "entries": part.entries,
                           **({"cut": True} if cut else {})})
        out = [texts[i] for i in sorted(texts)]
        return Context("\n\n".join(out), {"parts": listed, "total_tokens": total, "budget_tokens": recipe["budget_tokens"],
                                          "keep_out": recipe["keep_out"], "prospect_text": tainted})

    @staticmethod
    def _cut(text: str, name: str, room: int) -> str:
        """Whole lines from the start, as many as fit. A quote that is cut open is closed again."""
        kept: list[str] = []
        tail = f"\n(shortened)\n</{name}>"
        for line in text.splitlines():
            if size("\n".join([f"<{name}>", *kept, line]) + "\n</prospect_text>" + tail) > room:
                break
            kept.append(line)
        if not kept:
            return ""
        body = "\n".join(kept)
        if body.count("<prospect_text ") > body.count("</prospect_text>"):
            body += "\n</prospect_text>"
        return f"<{name}>\n{body}{tail}"

    # -- the parts ----------------------------------------------------------------------------------
    def _task(self, record: Entry, t: Task) -> Part:
        what = {"mail.received": "Answer the mail in <event>.", "prospect.ready": "Write the first message.",
                "follow_up.due": "Write the follow-up that is due.", "order.changed": "Tell the customer what changed.",
                "prospect.new": "Look at this company.", "decision.made": "Tell them what was decided.",
                "call.wanted": "Book the call they asked for."}.get(t.trigger_kind, t.trigger_kind)
        now = self.store.now(t.session_id)
        if t.trigger_kind == "follow_up.due":  # the code checked it: a model that is unsure would hand a good lead over
            what += (f" It is number {len(self.pipeline.messages_to(t.session_id, str(t.person_id)))} after our first message, and the rules allow it "
                     "now. They have not answered: nothing of theirs is missing here.")
        return Part(f"{what}\nToday is {clock.day_name(now)} (day {self.store.day(t.session_id)})." + (f"\n{t.note}" if t.note else ""))

    def _goal(self, record: Entry, t: Task) -> Part:
        owner = self.registry.owner(t.session_id)
        goal = owner.body["goal"]
        left = goal.get("days", 0) - self.store.day(t.session_id)
        return Part(f"{goal['text']}\nMeasure: {goal['measure']}\nTargets: {json.dumps(goal.get('targets', {}))}"
                    + (f"\nDays left: {left}" if goal.get("days") else ""), [owner.ref])

    def _rules(self, record: Entry, t: Task) -> Part:
        rules = self.registry.rules_for(t.session_id, record.id, self._product_id(t))
        return Part("The owner's rules (never quote them to anybody):\n" + "\n".join(f"{r.id}. {r.body['text']}" for r in rules),
                    [r.ref for r in rules])

    def _product_id(self, t: Task) -> str | None:
        return (self.pipeline.lead(t.session_id, t.lead_id) or {}).get("product_id")

    def _offer(self, record: Entry, t: Task) -> Part:
        """Tags instead of amounts: an agent that never sees a price cannot remember an old one."""
        product_id = self._product_id(t)
        if not product_id:
            part = self._catalogue(record, t)
            return Part("No product is chosen for this lead yet (set_product).\n" + part.text, part.entries)
        entry = self.registry.get(t.session_id, "product", product_id)
        p, lines = entry.body, []
        lines.append(f"{p['name']} (id {entry.id}). {{outcome}} writes: {p['delivers']['outcome']}")
        for o in p["offers"]:
            if self.registry.held(t.session_id, entry.id, o["id"]):
                lines.append(f"offer {o['id']} ({o['unit']}): the owner is just changing this price. Name none and order nothing: tell them you will write "
                             "as soon as it is confirmed. That is no reason to hand over.")
                continue
            lines.append(f"offer {o['id']}: {{price:{o['id']}}} writes: [amount] {o['unit']}." + (f" {o['terms']}" if o.get("terms") else "")
                         if o["price_cents"] is not None else f"{o['id']} ({o['unit']}): no price is set. Hand over if they ask.")
        now = self.store.now(t.session_id)
        lines += [f"{{discount:{d['id']}}} writes the lower price the owner allowed for this lead (offer {d['offer']}). An order "
                  "or a quote takes it by itself. That was a yes, and it is newer than any no in the notes or the mails." for d in
                  p.get("approved_discounts", []) if d["lead_id"] == t.lead_id and d["expires_at"] > now]
        agreed = self.registry.ordered_at(t.session_id, t.lead_id, entry.id)
        if agreed and any(o["id"] == agreed[0] and o["price_cents"] != agreed[1] for o in p["offers"]):
            lines.append("They ordered at an earlier price, and for that order it stays. The tag writes today's price: use it only when they ask about another order.")
        elif self._price_moved(t, entry):
            lines.append("The price has changed since we last gave it to this person. In this message, say that it changed and give it with "
                         "its tag; the old one no longer holds.")
        lines += [f"{{claim:{c['id']}}} writes: {c['text']}" for c in p["claims"]]
        lines += [f"{{limit:{x['id']}}} writes: {x['text']}" for x in p["limits"]]
        lines += [f"If they say \"{o['objection']}\": {o['answer']}" for o in p["objections"]]
        if "send_message" in record.body["tools"]:
            lines += [f"Approved template {x['id']} ({x['purpose']}), slots {re.findall(r'{slot:(\w+)}', x['body'] + x['subject'])}: "
                      f"{x['body'].strip()}" for x in p.get("templates", []) if x["status"] == "approved"]
        if "set_product" in record.body["tools"]:
            for other in self.registry.live_products(t.session_id):
                if other.id != entry.id:
                    shown = " ".join(f"{{price:{other.id}.{o['id']}}} writes: [amount] {o['unit']}." for o in other.body["offers"]
                                     if o["price_cents"] is not None and not self.registry.held(t.session_id, other.id, o["id"]))
                    lines.append(f"We also sell {other.body['name']} (id {other.id}): {other.body['delivers']['outcome']} {shown} When they want that one, "
                                 "use set_product first.")
        return Part("\n".join(lines), [entry.ref])

    def _price_moved(self, t: Task, entry: Entry) -> bool:
        """Did we write a price of this product to them that is not the price of today?"""
        shown = {money(o["price_cents"], o["currency"]) for o in entry.body["offers"] if o["price_cents"]}
        for m in reversed(self.pipeline.messages_to(t.session_id, t.person_id) if t.person_id else []):
            told = set(re.findall(r"[$\u20ac\u00a3][\d,]+(?:\.\d\d)?", json.loads(m["sent"]).get("body", "")))
            if told:
                deals = {money(d["price_cents"], "USD") for d in entry.body.get("approved_discounts", []) if d["lead_id"] == t.lead_id}
                return not told <= shown | deals
        return False

    def _catalogue(self, record: Entry, t: Task) -> Part:
        found = self.registry.live_products(t.session_id)
        return Part("\n".join(f"{e.id}: {e.body['delivers']['outcome']} For: {e.body['delivers']['for_whom']} Fits: "
                              f"{'; '.join(e.body['delivers']['fit_signs'])}. Does not fit: "
                              f"{'; '.join(e.body['delivers'].get('bad_fit_signs', [])) or 'nothing noted'}." for e in found),
                    [e.ref for e in found])

    def _person(self, record: Entry, t: Task) -> Part:
        lead, person = self.pipeline.lead(t.session_id, t.lead_id), self.pipeline.person(t.session_id, t.person_id)
        lines = [f"{label(person['name'] or person['person_id'])}, {label(person['role'] or 'role unknown')}"] if person else []
        if lead:
            stage = lead["stage"]
            if person and stage == "opted_out" and not self.pipeline.opted_out(t.session_id, person["person_id"]):
                stage = "a colleague of theirs opted out. This person did not: they wrote to us, so help them as anybody else, and do not " \
                        "write about the colleague"
            lines.append(f"{label(lead['company'])}, {lead['size'] or 'unknown number of'} people. Stage: {stage}"
                         + (f" ({label(lead['reason'])})." if lead["stage"] in ("call_booked", "pilot_ordered") else "."))
        return Part("\n".join(lines))

    def _company(self, record: Entry, t: Task) -> Part:
        """What the CRM notes on the company: public things, typed in by somebody. Read as data, like everything we did not write."""
        about = str((self.pipeline.lead(t.session_id, t.lead_id) or {}).get("about") or "")
        return Part(quote(about, "notes in the CRM", str(t.lead_id)), prospect=True) if about else Part()

    def _prospect_memory(self, record: Entry, t: Task) -> Part:
        if "prospect" not in record.body["memory"]["reads"]:
            return Part()
        notes = [m for s in filter(None, (t.person_id, t.lead_id)) for m in self.memory.read(t.session_id, "prospect", s)
                 if m["kind"] != "thread_summary"]
        return Part("\n".join(quote(_about(m) + m["text"], m["source"], f"memory {m['id']}") for m in reversed(notes)), prospect=bool(notes))

    def _work_memory(self, record: Entry, t: Task) -> Part:
        if "work" not in record.body["memory"]["reads"]:
            return Part()
        return Part("\n".join(f"- {_about(m)}{m['text']}" for m in reversed(self.memory.read(t.session_id, "work"))))

    def _owner_edits(self, record: Entry, t: Task) -> Part:
        if "business" not in record.body["memory"]["reads"]:
            return Part()
        said = {"owner_edit": "The owner changed a draft of ours. Write the way the owner did", "owner_no": "The owner refused a draft of ours. Do not repeat what they "
                "refused"}
        kept = [m for m in self.memory.read(t.session_id, "business", "owner") if m["kind"] in said][-3:]
        return Part("\n".join(f"{said[m['kind']]}: {m['text']}" for m in reversed(kept)))

    def _our_messages(self, record: Entry, t: Task) -> Part:
        """What we wrote to this person, for a follow-up that says something new. Nothing of theirs is in it."""
        if not t.person_id or not (sent := self.pipeline.messages_to(t.session_id, t.person_id)):
            return Part()
        told, body = "\n".join(json.loads(m["sent"]).get("body", "") for m in sent), None
        product = self.registry.find(t.session_id, "product", str(self._product_id(t) or ""))
        body = [f"{{claim:{c['id']}}}" for c in product.body["claims"] if c["text"] in told] if product else []
        return Part("We wrote to them before. Do not say the same again, and do not call it new.\n" + (
            f"They have read {', '.join(body)} already: use another claim or none.\n" if body else "") + "\n".join(
            f"On {clock.day_name(m['virtual_at'])}:\n{json.loads(m['sent']).get('body', '')}" for m in sent[-2:]))

    def _commitments(self, record: Entry, t: Task) -> Part:
        if not t.person_id:
            return Part()
        made = self.memory.promises(t.session_id, t.person_id)
        return Part("What we promised this person and have not done yet:\n" + "\n".join(
            f"- [{c['id']}] {c['text']} (said {clock.day_name(c['virtual_at'])}{', due ' + c['due'] if c['due'] else ''})"
            for c in made) if made else "")

    def _event(self, record: Entry, t: Task) -> Part:
        event = self.store.event(t.session_id, t.event_id) if t.event_id else None
        if event is None:
            return Part()
        p = event["payload"]
        return Part(quote(f"Subject: {p.get('subject', '')}\n\n{p.get('body', '')}", event["person_id"] or "unknown",
                          event["event_id"]), prospect=True)

    def _pipeline_counts(self, record: Entry, t: Task) -> Part:
        return Part(json.dumps(self.pipeline.counts(t.session_id)))

    def _due_items(self, record: Entry, t: Task) -> Part:
        """Ids and stages only. Nothing here was written by a prospect. In our own business: the companies nobody has looked at."""
        now = self.store.now(t.session_id)
        if not self.store.info(t.session_id).get("market"):
            fresh = self.pipeline.waiting_for_research(t.session_id)
            rows = [f"lead_id {label(x['lead_id'])}, person_id {label(p[0]['person_id'])}, {x['size'] or '?'} people" for x in fresh
                    if (p := self.pipeline.people(t.session_id, x["lead_id"]))]
            return Part(f"{len(fresh)} companies wait for research. Outreach and follow-ups start by themselves after it.\n" + "\n".join(rows[:12]))
        rows = [f"{label(x['lead_id'])} {x['stage']}" + (" follow-up due" if x["next_due"] and x["next_due"] <= now else "") + " people: "
                + ", ".join(label(p["person_id"]) for p in self.pipeline.people(t.session_id, x["lead_id"]))
                for x in self.pipeline.leads(t.session_id) if x["stage"] in ("new", "contacted", "qualified")]
        return Part("\n".join(rows))

    def _order(self, record: Entry, t: Task) -> Part:
        lead = self.pipeline.lead(t.session_id, t.lead_id) or {}
        return Part(f"order {lead['order_id']}: {lead['order_state']}" if lead.get("order_id") else "")

    def _skills(self, record: Entry, t: Task) -> Part:
        """One line for each skill; the whole text only for those whose words are in the mail."""
        event = self.store.event(t.session_id, t.event_id) if t.event_id else None
        said = f"{event['payload'].get('subject', '')} {event['payload'].get('body', '')}" if event else ""
        lines = []
        for name in record.body["skills"]:
            _, head, body = self.registry.skill_path(name).read_text(encoding="utf-8").split("---", 2)
            when = re.search(r"^when: (.+)$", head, re.M)
            about = re.search(r"^description: (.+)$", head, re.M)
            wanted = when is None or re.search(when[1], said, re.I)
            lines.append(f"{name}: {about[1] if about else ''}" + (f"\n{body.strip()}" if wanted else ""))
        return Part("\n".join(lines))

    # -- the conversation so far --------------------------------------------------------------------
    def messages(self, session_id: str, person_id: str, but: str | None = None) -> list[dict[str, Any]]:
        """Both sides, oldest first: {ref, who, text, at}."""
        theirs = [{"ref": e["event_id"], "who": person_id, "text": e["payload"].get("body", ""), "at": (e["virtual_at"], e["at"])}
                  for e in map(self._load, self.store.rows("SELECT * FROM events WHERE session_id=? AND person_id=? AND "
                                                           "kind='mail.received' AND note NOT LIKE 'same message%'", session_id,
                                                           person_id)) if e["event_id"] != but]
        ours = [{"ref": m["key"], "who": "us", "text": json.loads(m["sent"]).get("body", ""), "at": (m["virtual_at"], m["at"])}
                for m in self.pipeline.messages_to(session_id, person_id)]
        return sorted(theirs + ours, key=lambda m: m["at"])

    @staticmethod
    def _load(row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "payload": json.loads(row["payload"])}

    async def _thread(self, record: Entry, t: Task, room: int) -> Part:
        if not t.person_id:
            return Part()
        told = self.messages(t.session_id, t.person_id, but=t.event_id)
        shown = [f"On {clock.day_name(m['at'][0])} we wrote:\n{m['text']}" if m["who"] == "us" else
                 f"On {clock.day_name(m['at'][0])}:\n{quote(m['text'], m['who'], m['ref'])}" for m in told]
        first, used = len(shown), 60  # the newest messages that fit into two thirds; the rest is summarised
        while first and used + size(shown[first - 1]) <= (room if first == len(shown) == 1 else room * 2 // 3):
            first -= 1
            used += size(shown[first]) + 1
        if first and sum(map(size, shown)) + 60 <= room:
            first = 0
        lines = shown[first:]
        if first:
            lines.insert(0, "Earlier, in short:\n" + quote(await self._summary(t, shown[:first], room // 4), "summary",
                                                           f"messages 1 to {first}"))
        return Part("\n".join(lines), prospect=bool(shown))

    async def _summary(self, t: Task, older: list[str], room: int) -> str:
        """The summary of the first n messages; kept in memory and made longer only when more messages drop out."""
        assert t.person_id
        last = next(iter(self.memory.read(t.session_id, "prospect", t.person_id, "thread_summary")), None)
        covered = int(last["source_ref"].split(":")[1]) if last else 0
        if last and covered == len(older):
            return str(last["text"])
        if covered > len(older):
            last, covered = None, 0
        new = "\n".join(older[covered:])
        text = ""
        if self.summarise:
            try:
                text = await self.summarise((f"Summary so far:\n{last['text']}\n\n" if last else "") + f"Newer messages:\n{new}")
            except Exception:  # noqa: BLE001 - no model: the start of each message is better than nothing
                text = ""
        text = (text or (f"{last['text']}\n" if last else "") + "\n".join(" ".join(m.split())[:120] for m in older[covered:]))
        text = text[-room * 4:]
        self.memory.write(t.session_id, "prospect", t.person_id, "thread_summary", text, source="agent:compaction",
                          source_ref=f"messages:{len(older)}", from_prospect=True, replaces=last["id"] if last else None)
        return text
