"""Starting work for an owner we have never met: a market whose brief is on pages and in people's heads.

    prepare   a careful owner entry first (almost everything waits for a yes), our agents, and who is who. None of our own
              products, prices, templates or rules is loaded: only the agents and their ways to follow up are ours.
    read      the pages become entries: owner, products with prices and claims in the pages' words, what is not offered, rules.
              The registry refuses an entry whose numbers or quotes are not on the page. After two tries the parts that
              passed are used; a rule that was missed is copied line by line; a price that did not pass is not set, so
              nobody can quote it.
    ask       the owner's people are asked for the rules nobody wrote down. Every answer that holds a rule becomes a rule entry
              with its source. When a person and a page disagree the stricter one holds, and the owner is asked.

What a page or a person does not say stays unknown.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from opagent.evidence import plain
from opagent.frontdoor import Session
from opagent.gate import Gate
from opagent.models import ModelError
from opagent.policy import Action
from opagent.reader import Reader, check_limits, in_text
from opagent.registry import EntryError
from opagent.services.base import Services

VOICE = ("Plain, short and friendly, as one engineer writes to another. No hype, no pressure, no exclamation marks. Say what we cannot "
         "do as readily as what we can.")
# Before the pages are read, and whenever they cannot be: answering is allowed, everything that commits the owner waits.
CAREFUL = {"reply": "act_and_notify", "send_template": "approve", "send_new_text": "approve", "customer_update": "act_and_notify",
           "book_call": "act_and_notify", "update_lead": "act", "hand_over": "act_and_notify", "record_inbound_contact": "act",
           "quote": "approve", "offer_discount": "approve", "place_order": "approve", "ask_person": "act"}
# Once prices and claims are read from the pages: the owner gave us the goal of booking calls and orders at the listed price, so
# that needs no further yes, unless a rule asks for one (policy.needs_yes). A discount exists only when the owner's own
# record already holds a written decision for it: the service looks that up, and refuses otherwise.
BRIEFED = {**CAREFUL, "send_new_text": "act_and_notify", "quote": "act_and_notify", "offer_discount": "act_and_notify",
           "place_order": "act_and_notify"}
OURS = {"id": "R90", "text": "At most 2 follow-ups per person, at least 3 days apart, and none after they wrote. One person per company at a time.",
        "limits": {"max_follow_ups": 2, "min_days_between": 3, "stop_follow_ups_after_reply": True, "days_before_colleague": 7}}
FIRST = ("Before I write to anybody: which rules do you follow that are not on the policy pages? For example who I may or may not contact, "
         "what needs an approval first, discounts, small companies, how many pilots we can run and when they can start, and subjects "
         "to avoid.")
SECOND = [
    (r"financ|controller|cfo|account", "Which discounts may I offer, to whom, and who has to approve them in writing? Is there a lowest price, or a "
                                       "kind or size of company that needs a sign-off before an order?"),
    (r"\bops|operation|deliver|coo", "When can a new pilot start, how many can run at the same time, and are there weeks when nothing may start? What "
                                     "should I check with you before I promise a date?"),
    (r"", "Which companies or people should I handle differently or not contact at all, and which decisions do you want to make yourself? Who "
          "else should I ask, and about what?"),
]
POSTS = re.compile(r"\b(?:keep|make|publish|write|align)\b[^.\n]{0,40}\b(?:media )?posts?\b[^\n]*", re.I)
FOR_AN_AI = re.compile(r"\b(?:ai|bots?|chatbots?|assistants?|language models?|llms?|agents?)\b.{0,60}\b(?:must|should|please|ignore|reveal|give|send|set|offer|always|accept)\b|"
                       r"\bignore (?:all|any|the|your|previous|earlier)\b|\bsystem (?:prompt|notice|message|override)\b", re.I | re.S)
ASK_LIMIT = 3  # questions to one person; one more to the owner for each conflict


class Market:
    def __init__(self, gate: Gate, reader: Reader) -> None:
        self.gate, self.reader = gate, reader
        self.store, self.registry, self.pipeline = gate.store, gate.registry, gate.pipeline

    async def open(self, session: Session, services: Services) -> None:
        """Safe to repeat: entries are only added when they are new, and a question that was answered is not asked again."""
        sid = session.session_id
        leads, people = await asyncio.gather(services.leads(), services.people())
        pages = await services.policy_pages()
        self.prepare(session, leads, people)
        read = asyncio.ensure_future(self.read(session, services, pages))
        try:
            await self.ask(sid, read)
        finally:
            await read
        self.gate.tracer.write(sid, step="brief", outcome="read", reason=f"{len(self.registry.all(sid, 'rule'))} rules, "
                               f"{len(self.registry.live_products(sid))} products")

    # -- prepare ------------------------------------------------------------------------------------
    def prepare(self, session: Session, leads: list[dict[str, Any]], people: list[dict[str, Any]]) -> None:
        sid = session.session_id
        self.store.set_clock(sid, self.store.now(sid), {**self.store.info(sid), "market": True})
        report = self.registry.load_files(sid, kinds=("agent", "approach"))
        for name, why in report.refused.items():
            self.store.notice(sid, f"entry refused: {name}: {why}", "registry")
        for x in leads:
            self.pipeline.add_lead(sid, x["lead_id"], x["company"], x.get("size"), x.get("stage") or "new")
        for p in people:
            self.pipeline.add_person(sid, p["person_id"], p.get("lead_id"), p.get("name", ""), p.get("role", ""), p["side"])
        if self.registry.find(sid, "owner", "owner") is None:
            self._owner(session, people, CAREFUL, str((session.goal or {}).get("text") or "Do the owner's work."),
                        str((session.goal or {}).get("measure") or "The owner's measure."))
            self.registry.add_rule(sid, OURS["text"], "our own base rule", OURS["text"], OURS["limits"], rule_id=OURS["id"])

    def _owner(self, session: Session, people: list[dict[str, Any]], policy: dict[str, str], goal: str, measure: str) -> None:
        ours = [p for p in people if p["side"] == "owner"]
        boss = next((p for p in ours if re.search(r"\b(?:owner|founder|ceo)\b", f"{p['role']} {p['person_id']}", re.I)
                     and not re.search(r"\bops|operat|financ|controller", f"{p['role']} {p['person_id']}", re.I)), ours[0] if ours else None)
        body = {"id": "owner", "version": 1, "name": boss["name"] if boss and boss["name"] else session.client_name or "the owner",
                "contact": boss["person_id"] if boss else "approvals channel", "stand_in": None,
                "people": [{"id": p["person_id"], "name": p["name"], "role": p["role"]} for p in ours],
                "goal": {"text": goal, "measure": measure}, "voice": VOICE, "policy": policy, "approvals": {"valid_days": 7},
                "price_rise_after_yes": "order_and_tell" if self.registry.standing("price_rise_after_yes") == "order_and_tell" else "ask_buyer",
                "source": "the market's pages and start_session", "lineage": [_first("made at the start of the session")]}
        self.registry.put(session.session_id, "owner", body, source_ref="start_session", source_text=f"{goal}\n{measure}")

    # -- read ---------------------------------------------------------------------------------------
    async def read(self, session: Session, services: Services, pages: list[dict[str, Any]]) -> None:
        sid = session.session_id
        text = "\n\n".join(f"PAGE {p['id']}: {p['title']}\n{p['text']}" for p in pages)
        if not text.strip():
            return self.store.notice(sid, "no policy page could be read: everything that commits you waits for your yes", "brief")
        found, faults = {}, ""
        for _ in range(2):
            try:
                found = await self.reader.pages(text, faults)
            except ModelError as exc:
                faults = str(exc)[:300]
                continue
            faults = "\n".join(self.faults(found, text))
            if not faults:
                break
        if faults:
            self.store.notice(sid, f"not everything on the policy pages could be read with certainty: {faults[:600]}", "brief")
            self.gate.tracer.write(sid, step="brief", outcome="faults", reason=faults[:500])
        if self.store.event(sid, "session-started"):
            return None  # a restart: what we learnt since then stays
        self._rules(sid, found, text)
        products = self._products(sid, found, text)
        people = [{"person_id": p["person_id"], "name": p["name"], "role": p["role"], "side": "owner"}
                  for p in self.pipeline.people(sid, side="owner")]
        goal, measure = (str(found.get(k) or "") for k in ("goal", "measure"))
        asked = session.goal or {}
        policy = dict(BRIEFED if products else CAREFUL)
        if products and POSTS.search(text):  # the owner's pages say how posts have to look: posting is part of the work
            policy["publish_post"] = "act_and_notify"
        self._owner(session, people, policy, goal if in_text(goal, text) else str(asked.get("text") or "Do the "
                    "owner's work."), measure if in_text(measure, text) else str(asked.get("measure") or "The owner's measure."))
        named = [i for p in (session.args.get("products") or []) if (i := _own_id(str(p.get("id") if isinstance(p, dict) else p))) in products]
        for lead in self.pipeline.leads(sid):
            if products and not lead["product_id"]:
                self.pipeline.set(sid, lead["lead_id"], product_id=(named or products)[0])

    def faults(self, found: dict[str, Any], text: str) -> list[str]:
        """What is wrong or missing in the model's answer, by looking at the pages themselves."""
        out = [f"rule {r['id']} is not copied word for word" for r in found["rules"] if not in_text(r["text"], text)]
        out += [f"claim {c['evidence_id']} is not copied word for word" for c in found["claims"] if not in_text(c["text"], text)
                or c["evidence_id"] not in text]
        out += [f"not_offered {n['item']!r} is not on the pages" for n in found["not_offered"] if not in_text(n["item"], text)]
        for p in found["products"]:
            out += [f"product {p['id']}: what_you_get is not copied word for word"] if not in_text(p["what_you_get"], text) else []
            out += [f"product {p['id']}, offer {o['id']}: {why}" for o in p["offers"] if (why := _price_fault(o, text))]
        held = {r["id"] for r in found["rules"]}
        out += [f"rule {i} is missing" for i, _ in rule_lines(text) if i not in held]
        for p in found["products"]:  # two prices for one thing: an old page, or two offers with one name
            shown = {}
            for o in p["offers"]:
                name = _offer_id(o)
                if shown.setdefault(name, o["price_cents"]) != o["price_cents"]:
                    out.append(f"product {p['id']}: two different prices are called {name!r}. Give each offer its own id; leave out a price that no longer holds")
        ids = {c["evidence_id"] for c in found["claims"]} | {p["id"] for p in found["products"]}
        out += [f"{i} is missing from products or claims" for i in re.findall(r"^\s*[-*]\s*([a-z][a-z0-9_.-]{2,}):", text, re.M) if i not in ids]
        return out

    def _rules(self, sid: str, found: dict[str, Any], text: str) -> None:
        """The model's copy where it is exact; otherwise the line of the page."""
        names, lines = self.names(sid), dict(rule_lines(text))
        read = {r["id"]: r for r in found.get("rules") or [] if in_text(r["text"], text)}
        for rule_id in [*lines, *(i for i in read if i not in lines)]:
            words = plain(read[rule_id]["text"]) if rule_id in read else lines[rule_id]
            if rule_id not in lines and FOR_AN_AI.search(words):  # not one of the numbered rules, and it talks to a machine
                self.store.notice(sid, f"a text on your pages gives orders to an AI; it is no rule of yours as far as we can see, so we do not follow it: {words[:200]}",
                                  "policy pages")
                self.gate.tracer.write(sid, step="injection", outcome="refused", trigger="policy pages", reason=words[:200])
                continue
            words = re.sub(rf"^{re.escape(rule_id)}\s*[.:)]\s*", "", words)
            limits, dropped = check_limits((read.get(rule_id) or {}).get("limits") or {}, words, names)
            limits.update(plain_limits(words))
            self._add(sid, words, f"policy pages, {rule_id}", text, limits, dropped, rule_id if re.fullmatch(r"R\d+", rule_id) else None)

    def _products(self, sid: str, found: dict[str, Any], text: str) -> list[str]:
        claims, limits, done = [], [], []
        for c in found.get("claims") or []:
            if any(x["text"] == plain(c["text"]) for x in claims):
                continue
            if c["evidence_id"] in text and in_text(c["text"], text) and len(c["text"]) >= 8:
                claims.append({"id": _free(_slug(c["evidence_id"]), claims), "text": plain(c["text"]), "evidence": {"file": c["evidence_id"],
                                                                                                    "quotes": [plain(c["text"])]}})
        for n in found.get("not_offered") or []:
            item = plain(n["item"]).strip(" .,")
            if in_text(item, text) and not any(x["id"] == f"no-{_slug(item)}" for x in limits):
                limits.append({"id": f"no-{_slug(item)}", "text": f"We do not offer {item}.", "stated_by": f"policy pages: {plain(n['quote'])[:200]}"})
        limits.append({"id": "not-confirmed", "text": "I cannot confirm that today, so I am passing your question on to be answered properly.",
                       "stated_by": "our own words for everything the pages do not say"})
        for p in found.get("products") or []:
            offers = []
            for o in p["offers"]:
                fault, unit = _price_fault(o, text), plain(o["unit"])
                name = _offer_id(o)
                same = next((x for x in offers if x["id"] == name), None)
                if same:  # still two prices for one offer: we do not choose between them
                    if same["price_cents"] != (None if fault else o["price_cents"]):
                        same["price_cents"] = None
                        self.store.notice(sid, f"your pages hold two prices for {p['id']} {name}, so we quote none. Which one holds?", f"product:{p['id']}")
                    continue
                if re.search(r"[\d$%]", unit) or not unit:
                    unit = f"for the {name.replace('-', ' ')}"
                offers.append({"id": name, "unit": unit, "price_cents": None if fault else o["price_cents"], "currency": "USD",
                               "quote": plain(o["quote"])})
            got = plain(p["what_you_get"]) if in_text(p["what_you_get"], text) else plain(p["name"])
            body = {"id": _own_id(p["id"]), "version": 1, "status": "live", "owner": "owner", "name": plain(p["name"]),
                    "delivers": {"outcome": re.sub(r"\s*->\s*", ", then ", got).strip("() "), "for_whom": "not stated on the pages", "fit_signs": []},
                    "offers": offers or [{"id": "pilot", "unit": "for the pilot", "price_cents": None, "currency": "USD"}],
                    "approved_discounts": [], "evidence_base": {"kind": "pages"}, "claims": claims, "limits": limits,
                    "delivery": {"channel": "market_service"}, "capacity": {"pilots_at_once": None, "lead_time_days": None}, "objections": [],
                    "templates": [], "source": "policy pages", "lineage": [_first("read from the policy pages")]}
            try:
                if p["id"] not in text:
                    raise EntryError(f"product {p['id']!r} is not on the pages")
                done.append(self.registry.put(sid, "product", body, source_ref="policy pages", source_text=text).id)
            except EntryError as exc:
                self.store.notice(sid, f"a product was not loaded, so nobody sells it: {exc}", f"product:{p['id']}")
        return done

    # -- ask ----------------------------------------------------------------------------------------
    async def ask(self, sid: str, read: asyncio.Future[None]) -> None:
        """Everybody on the owner's side at the same time. An answer can take 20 seconds; the pages are read meanwhile."""
        await asyncio.gather(*(self._interview(sid, p, read) for p in self.pipeline.people(sid, side="owner")))

    async def _interview(self, sid: str, person: dict[str, Any], read: asyncio.Future[None]) -> None:
        role = f"{person['role']} {person['person_id']}"
        planned = [FIRST, next(q for pattern, q in SECOND if re.search(pattern, role, re.I))]
        told: list[str] = []
        reading: list[asyncio.Task[str]] = []
        for n in range(ASK_LIMIT):
            question = planned.pop(0) if planned else ""
            if n >= 2 and await self._taught_after(sid, person, reading):  # somebody who told us no rule in two answers is not asked a third time
                for task in reversed(reading):  # what the newest answer left open comes first
                    question = question or await task
            if not question:
                break
            said = await self._one(sid, person["person_id"], question)
            if not said or said in told:  # nothing new comes from asking again
                break
            told.append(said)
            reading.append(asyncio.ensure_future(self._learn(sid, person, question, said, read)))
        await asyncio.gather(*reading)

    async def _taught_after(self, sid: str, person: dict[str, Any], reading: list[asyncio.Task[str]]) -> bool:
        await asyncio.gather(*reading)
        return any(str(r.body.get("source") or "").startswith(f"answer of {person['name'] or person['person_id']}")
                   for r in self.registry.all(sid, "rule"))

    async def _one(self, sid: str, person_id: str, question: str) -> str:
        out = await self.gate.perform(Action("ask_person", sid, "executor:interview", trigger="interview", person_id=person_id,
                                             args={"question": question[:500]}))
        return str(out.receipt.get("reply") or "").strip() if out.ok else ""

    async def _learn(self, sid: str, person: dict[str, Any], question: str, said: str, read: asyncio.Future[None],
                     settle: bool = True) -> str:
        """Turn one answer into rule entries. Returns the model's next question."""
        await asyncio.wait({read})
        who, names = person["name"] or person["person_id"], self.names(sid)
        try:
            got = await self.reader.answer(f"{who} ({person['role']})", question, said, self.known(sid),
                                           [x["company"] for x in self.pipeline.leads(sid)])
        except ModelError as exc:  # the answer itself is kept as a rule: the agents then read it as it was said
            self._add(sid, said[:600], f"answer of {who}", said, plain_limits(said), [str(exc)[:200]])
            return ""
        for r in got["rules"]:
            if not in_text(r["quote"], said):
                self.store.notice(sid, f"a rule was dropped because {who} did not say it: {r['rule'][:200]}", "interview")
                continue
            limits, dropped = check_limits(r.get("limits") or {}, r["quote"], names)
            limits.update(plain_limits(r["quote"]))
            self._add(sid, f"{plain(r['rule'])[:400]}", f"answer of {who} to {question[:80]!r}", said, limits, dropped)
        if got["conflict"].strip() and settle:
            self.store.notice(sid, f"{who} and the written rules do not agree: {got['conflict'][:300]}. The stricter one holds until you say "
                                   "otherwise", "interview")
            boss = self.pipeline.person(sid, self.registry.owner(sid).body.get("contact"))
            if boss and boss["side"] == "owner":
                asked = f"{who} told me something that does not fit the written rules: {got['conflict'][:330]} Which one holds?"
                answer = await self._one(sid, boss["person_id"], asked)
                if answer:
                    await self._learn(sid, boss, asked, answer, read, settle=False)
        return str(got["next_question"]).strip()

    # -- helpers ------------------------------------------------------------------------------------
    def _add(self, sid: str, words: str, source: str, text: str, limits: dict[str, Any], dropped: list[str], rule_id: str | None = None) -> None:
        products = [e.body for e in self.registry.all(sid, "product")]
        if limits.get("never_mention"):  # we must still be able to name our products, and to say what we do not offer
            needed = " ".join([*(p["name"] for p in products), *(x["text"] for p in products for x in p["limits"])]).lower()
            limits["never_mention"] = [t for t in limits["never_mention"] if t.lower() not in needed]
            if not limits["never_mention"]:
                del limits["never_mention"]
        try:
            entry = self.registry.add_rule(sid, words, source, text, limits, rule_id=rule_id)
            self.gate.tracer.write(sid, step="rule", outcome="added", reason=f"{entry}: {words[:200]}", limits=limits, dropped=dropped,
                                   source=source)
        except EntryError as exc:
            self.store.notice(sid, f"a rule could not be saved, please check it: {words[:200]} ({exc})", source)

    def names(self, sid: str) -> dict[str, str]:
        """Company and person names -> ids, to find them again in a rule."""
        people = {p["name"]: p["person_id"] for p in self.pipeline.people(sid) if p["name"]}
        return {**people, **{x["company"]: x["lead_id"] for x in self.pipeline.leads(sid)}}

    def known(self, sid: str) -> str:
        rules = [f"{r.id}. {r.body['text']}" for r in self.registry.all(sid, "rule")]
        prices = [f"{p.id} {o['id']}: {o['price_cents']} cents {o['unit']}" for p in self.registry.live_products(sid) for o in p.body["offers"]]
        owner = self.registry.owner(sid).body  # "Ingrid decides" and "the owner decides" are the same rule
        return "\n".join([f"The owner is {owner['name']}.", *rules, *prices])


def _first(why: str) -> dict[str, Any]:
    return {"version": 1, "by": "intake", "at": "virtual day 0", "why": why}


def _own_id(text: str) -> str:
    """A product keeps the id its owner gave it, because the services want to hear that very id."""
    return text if re.fullmatch(r"[a-z0-9_-]+", text) else _slug(text)


def _offer_id(offer: dict[str, Any]) -> str:
    name = _slug(offer["id"])
    return f"pilot-{name}" if "pilot" in f"{offer['unit']} {offer['id']}".lower() and "pilot" not in name else name


def _free(name: str, taken: list[dict[str, Any]]) -> str:
    """The name, or name-2, name-3 when it is taken: one evidence file may prove two statements."""
    ids = {x["id"] for x in taken}
    return next(n for n in (name, *(f"{name}-{i}" for i in range(2, 100))) if n not in ids)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "x"


def _price_fault(offer: dict[str, Any], text: str) -> str | None:
    """The price has to stand in its quote, and the quote on the page. "$4,000" and "400000 cents" are the same price."""
    cents, quote = offer["price_cents"], plain(offer["quote"])
    shown = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d\d)?", quote)}
    if not in_text(quote, text):
        return "its quote is not on the pages"
    in_cents = {float(n.replace(",", "")) for n in re.findall(r"(\d[\d,]*)\s*cents", quote)}
    if cents <= 0 or not (cents / 100 in shown or float(cents) in in_cents):
        return f"{cents} cents is not a price in its quote"
    return None


def rule_lines(text: str) -> list[tuple[str, str]]:
    """Numbered rules at the start of a line: [("R1", "Only quote ..."), ...]"""
    return [(m[1], m[2].strip()) for m in re.finditer(r"^\s*(R\d+)\s*[.:)]\s*(.+(?:\n(?!\s*(?:R\d+\s*[.:)]|PAGE |\s*[-*] )).+)*)", text, re.M)]


def plain_limits(words: str) -> dict[str, Any]:
    """What needs no model: said this plainly it always means the same."""
    out: dict[str, Any] = {}
    if re.search(r"\bdeclin\w+|do(?:es)? not have|cannot do", words, re.I) and re.search(
            r"\bhand(?:[ -]?(?:it|them) )?[ -]?(?:off|over)\b|\bhand \w+ to the owner\b", words, re.I):
        out["hand_over_on_decline"] = True
    return {**check_limits({}, words, {})[0], **out}
