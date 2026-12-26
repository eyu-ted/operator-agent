"""The registries: owner, rules, products, agents and ways to follow up as entries, checked before anybody can read them.

Each session has its own entries. Nothing is looked up outside the session, so our own prices can never appear in the
Sim Hours market, and the market's never in ours. Two ways in, one check for both:

    load_files(session)          the YAML files (our own business). ``refresh`` reads them again when they changed.
    put(session, kind, entry)    one entry, for example made from a policy page. ``source_text`` is the page's words.

An entry is refused when it fails its schema, when a claim's evidence does not say what it quotes, when a price is not in
the text it came from, or when an agent loosens what its base holds. A refused entry is never read. If a file that was
good becomes invalid, its entry is "broken": no price or claim is sent from it until it is repaired.

When the owner changes a price and we cannot tell to what, or of which offer, the offers it may be about are on hold (``held``):
no price of theirs is given or used until the owner says more. A hold is a row in the database, so neither a restart nor an
edit to a registry file ends it; only a price from the owner does.

Every version is kept, with the virtual time it counts from (``effective``). The newest by that time is in force, so an event
that arrives late, after a newer one, does not bring an old price back. An entry's version is a hash of its content, so a message can name the entry it used.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from opagent import clock
from opagent.config import ROOT
from opagent.evidence import Evidence, plain
from opagent.store import DAY, Store

KINDS = ("owner", "rule", "product", "agent", "approach")
LATE = "arrived after a newer one"
TIERS = {"as_owner": 0, "act": 0, "act_and_notify": 1, "approve": 2, "never": 3}  # higher is stricter
SLOTS = {"agent", "owner", "role", "goal", "voice"}  # what [[...]] in an agent's instructions may name


class EntryError(ValueError):
    """An entry that may not be read."""


@dataclass(frozen=True)
class Entry:
    kind: str
    id: str
    hash: str
    body: dict[str, Any]
    source_ref: str
    effective: float = 0.0

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.hash}"


@dataclass
class Report:
    loaded: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)


def version_hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def merge(base: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """The child's values over the base's; mappings are merged, everything else is replaced."""
    out = copy.deepcopy(base)
    for k, v in child.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def loosened(base: dict[str, Any], agent: dict[str, Any]) -> list[str]:
    """What a finished agent record took away from its base."""
    out = [f"tool {t} is {agent['tools'][t]!r}, the base says {tier!r}" for t, tier in base["tools"].items()
           if TIERS[agent["tools"][t]] < TIERS[tier]]
    out += [f"safety line dropped: {s!r}" for s in base["safety"] if s not in agent["safety"]]
    out += [f"keep_out dropped: {s!r}" for s in base["context"]["keep_out"] if s not in agent["context"]["keep_out"]]
    if agent["limits"] != base["limits"]:
        out.append("only the base sets limits")
    out += [f"{k} {agent['model'][k]} is above the base's limit {top}" for k, top in base["limits"].items()
            if agent["model"][k] > top]
    return out


class Registry:
    def __init__(self, store: Store, directory: Path = ROOT / "registry") -> None:
        self.store, self.dir = store, directory
        self.evidence = Evidence(directory)
        schemas = {p.name.split(".")[0]: json.loads(p.read_text(encoding="utf-8"))
                   for p in (directory / "schemas").glob("*.schema.json")}
        for schema in schemas.values():  # the one shared part, "who changed it", is put in where it is named
            if schema.get("properties", {}).get("lineage"):
                schema["properties"]["lineage"] = schemas["lineage"]
        self.checks = {k: jsonschema.Draft202012Validator(schemas[k]) for k in KINDS}
        self._stamp: dict[str, str] = {}  # session -> the state of the files it was loaded from
        self.broken: dict[tuple[str, str, str], str] = {}  # (session, kind, id) -> why it may not be used now

    # -- the check ----------------------------------------------------------------------------------
    def problems(self, kind: str, body: dict[str, Any], source_text: str, base: dict[str, Any] | None = None) -> list[str]:
        errs = [f"{'/'.join(map(str, e.absolute_path)) or 'entry'}: {e.message[:200]}"
                for e in self.checks[kind].iter_errors(body)]
        if errs:
            return errs
        if kind == "product":
            errs = self.evidence.problems(body, source_text) + self._offer_problems(body, source_text)
        if kind == "agent":
            errs = [f"unknown slot [[{s}]]" for s in re.findall(r"\[\[(\w+)\]\]", body["instructions"]) if s not in SLOTS]
            errs += [f"no skill folder {s!r}" for s in body["skills"] if not self.skill_path(s).is_file()]
            parts = {p["source"] for p in body["context"]["parts"]}
            errs += [f"keep_out {what!r}, but its context asks for {sorted(parts & held)}" for what, held in
                     (("message_threads", {"thread"}), ("pipeline", {"pipeline_counts", "due_items"}))
                     if what in body["context"]["keep_out"] and parts & held]
            errs += loosened(base, body) if base else []
        return errs

    @staticmethod
    def _offer_problems(body: dict[str, Any], source_text: str) -> list[str]:
        """Ids are unique, and a price read from a page is a price the page shows."""
        errs = []
        for name in ("offers", "claims", "limits"):
            ids = [x["id"] for x in body[name]]
            errs += [f"{name}: {i!r} appears twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
        if body["evidence_base"]["kind"] != "pages":
            return errs
        for offer in body["offers"]:
            quote, cents = plain(offer.get("quote", "")), offer["price_cents"]
            if cents is None:
                continue
            shown = {f"{cents}", f"{cents // 100}", f"{cents // 100:,}", f"{cents / 100:.2f}", f"{cents / 100:,.2f}"}
            found = {n.rstrip(".,") for n in re.findall(r"\d[\d,.]*", quote)}
            if not quote or quote not in plain(source_text):
                errs.append(f"offer {offer['id']}: its quote is not in the source text")
            elif not shown & found:
                errs.append(f"offer {offer['id']}: {cents} cents is not a number in its quote")
        return errs

    # -- putting entries in -------------------------------------------------------------------------
    def put(self, session_id: str, kind: str, body: dict[str, Any], *, source_ref: str, source_text: str,
            effective: float = 0.0, base: dict[str, Any] | None = None) -> Entry:
        """Check one entry and make it current from ``effective`` (virtual seconds) on. Raises EntryError."""
        errs = self.problems(kind, body, source_text, base)
        if errs:
            raise EntryError(f"{kind} {body.get('id')!r} refused: " + "; ".join(errs[:6]))
        entry = Entry(kind, body["id"], version_hash(body), body, source_ref, effective)
        now = self.find(session_id, kind, entry.id)
        if now is None or now.hash != entry.hash or effective:
            self.store.run("INSERT INTO entries(session_id, kind, id, hash, body, source_ref, source_text, effective, at) "
                           "VALUES (?,?,?,?,?,?,?,?,?)", session_id, kind, entry.id, entry.hash,
                           json.dumps(body, ensure_ascii=False), source_ref, source_text, effective, time.time())
        self.broken.pop((session_id, kind, entry.id), None)
        return entry

    def load_files(self, session_id: str, kinds: tuple[str, ...] = KINDS) -> Report:
        """Every YAML entry of these kinds. A bad one is refused and named in the report; the others still load."""
        report = Report()
        if "agent" in kinds:
            self._load_agents(session_id, report)
        for kind, folder in (("owner", "owners"), ("rule", "rules"), ("product", "products"), ("approach", "approaches")):
            if kind not in kinds:
                continue
            seen = set()
            for path in sorted((self.dir / folder).glob("*.yaml")):
                for body, text in self._read(path, kind, report):
                    seen.add(body.get("id"))
                    self._try(session_id, kind, body, path, text, report)
            for entry in self.all(session_id, kind):  # its file is gone: do not go on selling from an old copy
                if entry.id not in seen and entry.source_ref.startswith("registry/"):
                    self.broken[session_id, kind, entry.id] = "its file is gone"
        self._stamp[session_id] = self._files_stamp()
        return report

    def _load_agents(self, session_id: str, report: Report) -> None:
        raw = {}
        for path in sorted((self.dir / "agents").glob("*.yaml")):
            for body, text in self._read(path, "agent", report):
                raw[body.get("id")] = (body, path, text)
        for body, path, text in raw.values():
            parent = raw.get(body.get("extends"), (None,))[0] if body.get("extends") else None
            if body.get("extends") and parent is None:
                self._refuse(session_id, "agent", str(body.get("id")), f"no base agent {body['extends']!r}", report)
            elif parent is not None and parent.get("extends"):
                self._refuse(session_id, "agent", str(body.get("id")), "a base agent cannot have a base", report)
            elif parent is not None and self.problems("agent", parent, text):
                self._refuse(session_id, "agent", str(body.get("id")), "its base agent is not valid", report)
            else:
                full = merge(parent, body) if parent else body
                self._try(session_id, "agent", full, path, text, report, base=parent)

    def _read(self, path: Path, kind: str, report: Report) -> list[tuple[dict[str, Any], str]]:
        text = path.read_text(encoding="utf-8")
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            report.refused[f"{kind} file {path.name}"] = f"not YAML: {str(exc)[:200]}"
            for session_id, entry_id in self.store.run("SELECT DISTINCT session_id, id FROM entries WHERE source_ref=?",
                                                       self._ref(path)):
                self.broken[session_id, kind, entry_id] = "its file is not YAML"
            return []
        items = data if isinstance(data, list) else [data]
        return [(x, text) for x in items if isinstance(x, dict)]

    def _try(self, session_id: str, kind: str, body: dict[str, Any], path: Path, text: str, report: Report,
             base: dict[str, Any] | None = None) -> None:
        """Put an entry from a file, but only when the file says something new. Otherwise a restart, or an edit to another
        file, would bring back the price from before the owner changed it in an event."""
        ref = self._ref(path)
        last = self.store.run("SELECT hash, body FROM entries WHERE session_id=? AND kind=? AND id=? AND source_ref=? ORDER BY n DESC "
                              "LIMIT 1", session_id, kind, str(body.get("id")), ref)
        if last and last[0][0] == version_hash(body):
            self.broken.pop((session_id, kind, str(body["id"])), None)
            return
        try:
            known = self.find(session_id, kind, str(body.get("id"))) is not None  # an edit counts from now on, the first copy always
            entry = self.put(session_id, kind, body, source_ref=ref, source_text=text, base=base,
                             effective=self.store.now(session_id) if known else 0.0)
            report.loaded.append(f"{kind} {entry.ref}")
            if last and kind == "product":
                before = {o["id"]: o["price_cents"] for o in json.loads(last[0][1])["offers"]}
                for offer in body["offers"]:  # a new price in the product's own file is the owner's word; any other edit is not
                    if offer["price_cents"] != before.get(offer["id"]):
                        self._release(session_id, entry.id, offer["id"], self.store.now(session_id), offer["price_cents"])
        except EntryError as exc:
            self._refuse(session_id, kind, str(body.get("id")), str(exc), report)

    def _refuse(self, session_id: str, kind: str, entry_id: str, why: str, report: Report) -> None:
        report.refused[f"{kind} {entry_id}"] = why
        self.broken[session_id, kind, entry_id] = why

    @staticmethod
    def _ref(path: Path) -> str:
        return f"registry/{path.parent.name}/{path.name}"

    def _files_stamp(self) -> str:
        files = [p for f in ("agents", "owners", "rules", "products", "approaches") for p in sorted((self.dir / f).glob("*.yaml"))]
        return "|".join(f"{p.name}:{p.stat().st_mtime_ns}:{p.stat().st_size}" for p in files)

    def refresh(self, session_id: str) -> Report | None:
        """For a session made from files: read them again if one changed. The gate calls this before each send, so a
        price changed in the YAML file is used by the very next message; there is no cached offer to go stale."""
        if not self.store.info(session_id).get("from_files") or self._stamp.get(session_id) == self._files_stamp():
            return None
        return self.load_files(session_id)

    # -- the owner changes something while a session runs -------------------------------------------
    def owner_change(self, session_id: str, payload: dict[str, Any], source_ref: str,
                     limits: dict[str, Any] | None = None, at: float | None = None) -> list[str]:
        """An ``owner.changed`` event: the new price and the new rule, from the event itself (the pages keep the old one).
        Before its effective day the old entry stays current. Returns what changed, in words. ``limits``: the numbers a
        reader found in the new rule. ``at``: when the owner said it (virtual); it may reach us late.

        A price that fits exactly one offer is applied. One that may be about several puts all of those on hold, and nothing
        else: other products, other offers, claims and plain answers go on."""
        at = self.store.now(session_id) if at is None else at
        started, first = self.store.started(session_id), payload.get("effective_day")
        effective = max(at, started + first * DAY) if isinstance(first, (int, float)) and not isinstance(first, bool) else at
        text, rule, said = json.dumps(payload, ensure_ascii=False), str(payload.get("new_rule") or ""), []
        with self.store.tx():
            prices = price_fields(payload)
            for name, about, cents in prices:
                said += self._new_price(session_id, payload, about, cents, f'"{name}": {payload[name]}', name, source_ref, text, effective)
            late = bool(prices) and bool(said) and all(LATE in x for x in said)
            if rule and not (late and not limits):  # a price that no longer holds is no rule for anybody
                added = self.add_rule(session_id, rule, source_ref, text, limits, sets=True, effective=effective, by="owner")
                said.append(f"new rule: {added}")
                if not prices and (cents := price_in_words(rule)) is not None:  # only the sentence holds the price
                    said += self._new_price(session_id, payload, None, cents, rule, "the new rule", source_ref, text, effective)
        return said

    def _new_price(self, session_id: str, payload: dict[str, Any], about: str | None, cents: int, quote: str, name: str, source_ref: str,
                   text: str, effective: float) -> list[str]:
        """``cents`` 0: a price moved and the event does not say to what."""
        meant = self.meant_offers(session_id, payload, about)
        shown = f"{name}={cents}" if cents else f"{name} (no usable amount)"
        if not meant:
            return [f"{shown} fits no offer we hold: ask the owner"]
        if len(meant) == 1 and cents:
            entry, offer = meant[0]
            try:
                self.set_price(session_id, entry.id, offer, cents, quote, source_ref, text, effective)
                now = next(o["price_cents"] for o in self.get(session_id, "product", entry.id).body["offers"] if o["id"] == offer)
                if effective > self.store.now(session_id):
                    return [f"{entry.id} {offer} will be {cents} cents from {clock.day_name(effective)} on"]
                if now != cents:
                    return [f"{entry.id} {offer}: a change to {cents} cents {LATE}, so {now} cents stays"]
                return [f"{entry.id} {offer} is now {cents} cents"]
            except EntryError as exc:
                shown += f" could not be applied ({exc})"
        for entry, offer in meant:
            self.hold(session_id, entry.id, offer, cents, "the owner changed a price and did not say clearly which one, or to what", source_ref, effective)
        return [f"{shown}: we cannot tell which price that is; not quoted until then: " + ", ".join(f"{e.id} {o}" for e, o in meant) + ". Please tell us"]

    def meant_offers(self, session_id: str, payload: dict[str, Any], about: str | None = None) -> list[tuple[Entry, str]]:
        """Every offer a price change may be about: one when it is clear, none when we sell nothing like it."""
        rule, wanted = str(payload.get("new_rule") or "").lower(), str(payload.get("product_id") or "")
        live = self.live_products(session_id)
        if wanted:
            product = self.find(session_id, "product", wanted) or next(
                (p for p in self.all(session_id, "product") if _plain_name(wanted) in (_plain_name(p.id), _plain_name(p.body["name"]))), None)
            products = [product] if product else []
        else:
            products = [p for p in live if names_product(rule, p)] or live
        found: list[tuple[int, Entry, str]] = []
        for p in products:
            offers = [o["id"] for o in p.body["offers"] if o["price_cents"] is not None] or [o["id"] for o in p.body["offers"]]
            every = [o["id"] for o in p.body["offers"]]
            if about:
                found += [(how, p, o) for o in every if (how := offer_named(o, about))]
            else:
                words = re.findall(r"[a-z]{3,}", re.sub(r"\b(?:this|next|last|from|since|until|end of|start of)\s+(?:the\s+|this\s+|next\s+)?\w+", " ", rule))
                in_rule = [o for o in every if any(offer_named(o, w) for w in words)]
                found += [(1, p, o) for o in in_rule or offers]
        if about and not found:  # a word none of our offers has: it may be another name for any of them
            found = [(1, p, o["id"]) for p in products for o in p.body["offers"] if o["price_cents"] is not None]
        best = max((how for how, _, _ in found), default=0)
        return [(p, o) for how, p, o in found if how == best]

    def set_price(self, session_id: str, product_id: str, offer_id: str, cents: int, quote: str, source_ref: str, text: str, effective: float) -> None:
        def change(body: dict[str, Any]) -> None:
            offer = next(o for o in body["offers"] if o["id"] == offer_id)
            offer.update(price_cents=cents, quote=quote)
            for d in body.get("approved_discounts", []):  # a decision of "10 percent" is ten percent of the price in force
                if d["offer"] == offer_id and d.get("follows_price"):
                    d["price_cents"] = cents * (100 - d["percent"]) // 100

        self._change(session_id, product_id, change, f"{source_ref}: {offer_id} price", text, effective, ends_at=f": {offer_id} price")
        self._release(session_id, product_id, offer_id, effective, cents)

    def _change(self, session_id: str, product_id: str, change: Callable[[dict[str, Any]], None], why: str, text: str, effective: float,
                ends_at: str = "") -> None:
        """Change a product from ``effective`` on. Versions that start later get the same change, up to one that settles the same
        thing itself (``ends_at``: how its reason ends)."""
        if self.store.run("SELECT 1 FROM entries WHERE session_id=? AND kind='product' AND id=? AND source_ref=? AND effective=?", session_id,
                          product_id, why, effective):
            return  # the same event once more
        rows = self.store.run("SELECT source_ref, effective, body, source_text FROM entries WHERE session_id=? AND kind='product' AND id=? "
                              "ORDER BY effective, n", session_id, product_id)
        before = [r for r in rows if r[1] <= effective] or rows[:1]
        last_of = {r[1]: r for r in rows if r[1] > effective}  # the one that counts of each later moment
        todo = [(why, effective, before[-1][2], before[-1][3])]
        for ref, start, body, source in last_of.values():
            if ends_at and str(ref).endswith(ends_at):
                break
            todo.append((ref, start, body, source))
        for ref, start, held, source in todo:
            body = json.loads(held)
            change(body)
            body["version"] += 1
            body["lineage"].append({"version": body["version"], "by": "owner", "at": f"virtual day {self.store.day(session_id)}", "why": why})
            # evidence was checked when the claims came in, and they did not change: keep that text next to the new one
            self.put(session_id, "product", body, source_ref=ref, source_text=f"{source}\n{text}", effective=start)

    # -- prices that may not be used now ------------------------------------------------------------
    def hold(self, session_id: str, product_id: str, offer_id: str, cents: int, why: str, source_ref: str, start: float) -> None:
        newer = self.store.run("SELECT 1 FROM entries WHERE session_id=? AND kind='product' AND id=? AND effective>? AND source_ref LIKE ?",
                               session_id, product_id, start, f"%: {offer_id} price")
        if not newer:  # else the owner has said since then what it costs, and this event only came late
            self.store.run("INSERT OR IGNORE INTO holds(session_id, product_id, offer_id, cents, why, ref, start) VALUES (?,?,?,?,?,?,?)", session_id,
                           product_id, offer_id, cents, why, source_ref, start)

    def _release(self, session_id: str, product_id: str, offer_id: str, at: float, cents: int | None) -> None:
        """The owner named a price for this offer. When it is the very amount we could not place, its other candidates are free too."""
        refs = self.store.run("SELECT ref FROM holds WHERE session_id=? AND product_id=? AND offer_id=? AND until IS NULL AND cents=? AND cents>0",
                              session_id, product_id, offer_id, cents)
        self.store.run("UPDATE holds SET until=? WHERE session_id=? AND product_id=? AND offer_id=? AND until IS NULL AND start<=?", at, session_id,
                       product_id, offer_id, at)
        for (ref,) in refs:
            self.store.run("UPDATE holds SET until=? WHERE session_id=? AND ref=? AND until IS NULL AND cents=?", at, session_id, ref, cents)

    def held(self, session_id: str, product_id: str | None, offer_id: str | None = None) -> str | None:
        """Why this offer (or any offer of the product) may not be priced now; None when nothing stands in the way."""
        now = self.store.now(session_id)
        rows = self.store.run("SELECT why FROM holds WHERE session_id=? AND product_id=? AND (? IS NULL OR offer_id=?) AND start<=? AND "
                              "(until IS NULL OR until>?) ORDER BY n DESC LIMIT 1", session_id, product_id, offer_id, offer_id, now, now)
        return str(rows[0][0]) if rows else None

    def open_holds(self, session_id: str, ref: str | None = None) -> list[dict[str, Any]]:
        """Prices the owner still has to explain."""
        return self.store.rows("SELECT * FROM holds WHERE session_id=? AND until IS NULL AND (? IS NULL OR ref=?) ORDER BY n", session_id, ref, ref)

    def moved(self, session_id: str, product_id: str) -> list[str]:
        """Offers of a product whose price was on hold and has been confirmed since."""
        return [r[0] for r in self.store.run("SELECT DISTINCT offer_id FROM holds WHERE session_id=? AND product_id=? AND until IS NOT NULL", session_id, product_id)
                if not self.held(session_id, product_id, r[0])]

    def has_moved(self, session_id: str, product_id: str, offer_id: str) -> bool:
        """Has this offer had more than one price up to now, or been on hold?"""
        now = self.store.now(session_id)
        return len({cents for effective, _, cents in self.prices(session_id, product_id, offer_id) if effective <= now}) > 1 or bool(self.store.run(
            "SELECT 1 FROM holds WHERE session_id=? AND product_id=? AND offer_id=?", session_id, product_id, offer_id))

    def ordered_at(self, session_id: str, lead_id: str | None, product_id: str) -> tuple[str, int] | None:
        """(offer, cents) of this company's last order of the product: what was agreed, whatever the price is today."""
        rows = self.store.run("SELECT json_extract(sent, '$.offer'), json_extract(sent, '$.price_cents') FROM outbox WHERE session_id=? AND lead_id=? AND "
                              "kind='place_order' AND state='done' AND json_extract(action, '$.product_id')=? ORDER BY virtual_at DESC, at DESC LIMIT 1",
                              session_id, lead_id, product_id)
        return (rows[0][0], rows[0][1]) if rows else None

    def prices(self, session_id: str, product_id: str, offer_id: str) -> list[tuple[float, float, int]]:
        """(counts from, saved at, cents) of every price this offer ever had, in the order they count."""
        rows = self.store.run("SELECT effective, at, body FROM entries WHERE session_id=? AND kind='product' AND id=? ORDER BY effective, n",
                              session_id, product_id)
        return [(r[0], r[1], o["price_cents"]) for r in rows for o in json.loads(r[2])["offers"] if o["id"] == offer_id and o["price_cents"]]

    def add_rule(self, session_id: str, rule: str, source_ref: str, text: str, limits: dict[str, Any] | None = None, *,
                 rule_id: str | None = None, sets: bool = False, effective: float = 0.0, by: str = "intake") -> str:
        """A rule from a page, a person or an event. The same words from the same source are the same rule."""
        held = self.all(session_id, "rule", latest=True)
        same = next((e for e in held if e.id == rule_id or e.body["text"] == rule and e.body.get("source") == source_ref), None)
        numbers = [int(re.sub(r"\D", "", e.id)) for e in held] or [0]
        owner = next((e.id for e in self.all(session_id, "owner")), "owner")
        body = {"id": same.id if same else rule_id or f"R{max(numbers) + 1}", "version": same.body["version"] if same else 1, "text": rule,
                "owner": owner, "scope": {"level": "business"}, "kept_by": "gate" if limits else "agent", "source": source_ref,
                "lineage": [{"version": 1, "by": by, "at": f"virtual day {self.store.day(session_id)}", "why": source_ref}],
                **({"limits": limits} if limits else {}), **({"sets": True} if sets else {})}
        return self.put(session_id, "rule", body, source_ref=source_ref, source_text=text, effective=effective).id

    def add_discount(self, session_id: str, product_id: str, discount: dict[str, Any]) -> str:
        """Called by the gate only, after the owner approved exactly this discount."""
        self.get(session_id, "product", product_id)

        def change(body: dict[str, Any]) -> None:
            mine = dict(discount)
            if mine.get("follows_price"):
                mine["price_cents"] = next(o["price_cents"] for o in body["offers"] if o["id"] == mine["offer"]) * (100 - mine["percent"]) // 100
            body["approved_discounts"] = [d for d in body.get("approved_discounts", []) if d["id"] != mine["id"]] + [mine]

        self._change(session_id, product_id, change, f"approval {discount['approval_id']}", json.dumps(discount), self.store.now(session_id))
        return str(discount["id"])

    def approve_template(self, session_id: str, product_id: str, template_id: str, words: str, approval_id: str) -> None:
        """Called by the gate only, after the owner approved exactly these words. Other words in the entry stay "proposed"."""
        self.get(session_id, "product", product_id)

        def change(body: dict[str, Any]) -> None:
            for t in body.get("templates", []):
                if t["id"] == template_id and template_words(t) == words:
                    t.update(status="approved", approved_by=body["owner"], approved_at=f"virtual day {self.store.day(session_id)}, {approval_id}")

        self._change(session_id, product_id, change, f"approval {approval_id}: template {template_id}", "", self.store.now(session_id))

    # -- reading ------------------------------------------------------------------------------------
    def find(self, session_id: str, kind: str, entry_id: str, latest: bool = False) -> Entry | None:
        """The version in force at the session's virtual time (``latest``: also one that starts later)."""
        upto = float("inf") if latest else self.store.now(session_id)
        rows = self.store.run("SELECT hash, body, source_ref, effective FROM entries WHERE session_id=? AND kind=? AND id=? AND "
                              "effective<=? ORDER BY effective DESC, n DESC LIMIT 1", session_id, kind, entry_id, upto)
        return Entry(kind, entry_id, rows[0][0], json.loads(rows[0][1]), rows[0][2], rows[0][3]) if rows else None

    def get(self, session_id: str, kind: str, entry_id: str) -> Entry:
        """Like find, but an entry that is missing or broken is an error, never a guess."""
        why = self.broken.get((session_id, kind, entry_id))
        entry = self.find(session_id, kind, entry_id)
        if why or entry is None:
            raise EntryError(f"no usable {kind} {entry_id!r} in this session" + (f": {why}" if why else ""))
        return entry

    def all(self, session_id: str, kind: str, latest: bool = False) -> list[Entry]:
        ids = [r[0] for r in self.store.run("SELECT id FROM entries WHERE session_id=? AND kind=? GROUP BY id ORDER BY MIN(n)",
                                            session_id, kind)]
        found = [self.find(session_id, kind, i, latest) for i in ids if (session_id, kind, i) not in self.broken]
        return [e for e in found if e is not None]

    def owner(self, session_id: str) -> Entry:
        found = self.all(session_id, "owner")
        if len(found) != 1:
            raise EntryError(f"a session needs exactly one owner entry, this one has {len(found)}")
        return found[0]

    def standing(self, name: str) -> Any:
        """A setting of our own owner that also holds in a market whose owner entry is made from its pages. None when it cannot be read."""
        for path in sorted((self.dir / "owners").glob("*.yaml")):
            for body, _ in self._read(path, "owner", Report()):
                if name in body:
                    return body[name]
        return None

    def live_products(self, session_id: str) -> list[Entry]:
        return [e for e in self.all(session_id, "product") if e.body["status"] == "live"]

    def rules_for(self, session_id: str, agent: str | None = None, product: str | None = None) -> list[Entry]:
        """The rules that hold for this agent and product: every business rule, and those scoped to one of them."""
        def holds(scope: dict[str, Any]) -> bool:
            return scope["level"] == "business" or scope["id"] == (agent if scope["level"] == "agent" else product)

        return [r for r in self.all(session_id, "rule") if holds(r.body["scope"])]

    def agents_for(self, session_id: str, trigger: str) -> list[Entry]:
        return [a for a in self.all(session_id, "agent") if trigger in a.body["triggers"]]

    def skill_path(self, name: str) -> Path:
        return self.dir / "skills" / name / "SKILL.md"


def template_words(template: dict[str, Any]) -> str:
    """What the owner reads and says yes to."""
    return f"{template['subject']}\n\n{template['body']}".strip()


def price_fields(payload: dict[str, Any]) -> list[tuple[str, str | None, int]]:
    """(field, the word for the offer or None, whole cents) of every new price in an owner.changed event. An amount that cannot
    be one counts as 0: the price moved, and we do not know to what. "old_price_cents" and "min_price_cents" are no new prices."""
    out = []
    for name, value in payload.items():
        m = re.fullmatch(r"(?:new_)?(?:([a-z0-9_]+)_)?price_cents", name)
        if not m or re.search(r"(?:^|_)(?:old|previous|former|min|max|minimum|maximum|floor)(?:_|$)", m[1] or ""):
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        out.append((name, m[1], value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0))
    return out


def price_in_words(rule: str) -> int | None:
    """The new price when only the sentence holds it: "pilot price is $4,500 (450000 cents)". 0: a price moved and we cannot read
    for certain to what. None: the sentence is not about a new price (a limit such as "never below $3,000" is a rule)."""
    amount = r"(?:\$\s?|\b)\d"
    a_limit = re.compile(rf"\b(?:above|below|under|over|at least|at most|more than|less than|up to|discount of|refund of)\s+{amount}|"
                         rf"\b(?:minimum|maximum|lowest|highest|floor|budget)\b[^.]{{0,25}}?{amount}|{amount}[\d,.]*\s*(?:off|discount|refund)\b", re.I)
    about = [s for s in re.split(r"(?<=[.!?;])\s+", rule) if re.search(r"\bpric\w+|\bcosts?\b|\b(?:is|are|now|to)\s+(?:now\s+)?\$", s, re.I)
             and not a_limit.search(s)]
    text = " ".join(about)
    cents = {int(n.replace(",", "")) for n in re.findall(r"(\d[\d,]*)\s*cents", text)} or \
            {round(float(n.replace(",", "")) * 100) for n in re.findall(r"\$\s?(\d[\d,]*(?:\.\d\d)?)", text)}
    if not cents:
        moved = re.search(r"\bpric\w+\s+(?:\w+\s+){0,3}?(?:chang\w+|new|ris\w+|rose|rais\w+|increas\w+|drop\w*|goes? (?:up|down))\b|\bnew price", text, re.I)
        return 0 if moved and not re.search(r"\b(?:never|only|always|ask|quote|when|if|whenever)\b", text, re.I) else None
    return cents.pop() if len(cents) == 1 else 0


def offer_named(offer_id: str, word: str) -> int:
    """2: this very name; 1: the name holds the word ("pilot" in "pilot-addon", "quarter" in "quarterly"); 0: no."""
    offer, word = re.sub(r"[^a-z0-9]+", "-", offer_id.lower()), re.sub(r"[^a-z0-9]+", "-", word.lower())
    if offer == word:
        return 2
    parts = [p for p in offer.split("-") if len(p) >= 4]
    return int(any(w.startswith(p) or p.startswith(w) for p in parts for w in word.split("-") if len(w) >= 4))


def _plain_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def names_product(text: str, product: Entry) -> bool:
    """The text says this product's id or name, as whole words."""
    low = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", low) for n in {re.sub(r"[^a-z0-9]+", " ", x.lower()).strip() for x in (
        product.id, product.body["name"])} if n)
