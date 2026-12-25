"""The registries: owner, rules, products and agents as entries, checked before anybody can read them.

Each session has its own entries. Nothing is looked up outside the session, so our own prices can never appear in the
Sim Hours market, and the market's never in ours. Two ways in, one check for both:

    load_files(session)          the YAML files (our own business). ``refresh`` reads them again when they changed.
    put(session, kind, entry)    one entry, for example made from a policy page. ``source_text`` is the page's words.

An entry is refused when it fails its schema, when a claim's evidence does not say what it quotes, when a price is not in
the text it came from, or when an agent loosens what its base holds. A refused entry is never read. If a file that was
good becomes invalid, its entry is "broken": no price or claim is sent from it until it is repaired.

Every version is kept. An entry's version is a hash of its content, so a message can name the entry it used.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from opagent.config import ROOT
from opagent.evidence import Evidence, plain
from opagent.store import DAY, Store

KINDS = ("owner", "rule", "product", "agent")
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
        entry = Entry(kind, body["id"], version_hash(body), body, source_ref)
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
        for kind, folder in (("owner", "owners"), ("rule", "rules"), ("product", "products")):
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
        last = self.store.run("SELECT hash FROM entries WHERE session_id=? AND kind=? AND id=? AND source_ref=? ORDER BY n DESC "
                              "LIMIT 1", session_id, kind, str(body.get("id")), ref)
        if last and last[0][0] == version_hash(body):
            self.broken.pop((session_id, kind, str(body["id"])), None)
            return
        try:
            entry = self.put(session_id, kind, body, source_ref=ref, source_text=text, base=base)
            report.loaded.append(f"{kind} {entry.ref}")
        except EntryError as exc:
            self._refuse(session_id, kind, str(body.get("id")), str(exc), report)

    def _refuse(self, session_id: str, kind: str, entry_id: str, why: str, report: Report) -> None:
        report.refused[f"{kind} {entry_id}"] = why
        self.broken[session_id, kind, entry_id] = why

    @staticmethod
    def _ref(path: Path) -> str:
        return f"registry/{path.parent.name}/{path.name}"

    def _files_stamp(self) -> str:
        files = [p for f in ("agents", "owners", "rules", "products") for p in sorted((self.dir / f).glob("*.yaml"))]
        return "|".join(f"{p.name}:{p.stat().st_mtime_ns}:{p.stat().st_size}" for p in files)

    def refresh(self, session_id: str) -> Report | None:
        """For a session made from files: read them again if one changed. The gate calls this before each send, so a
        price changed in the YAML file is used by the very next message; there is no cached offer to go stale."""
        if not self.store.info(session_id).get("from_files") or self._stamp.get(session_id) == self._files_stamp():
            return None
        return self.load_files(session_id)

    # -- the owner changes something while a session runs -------------------------------------------
    def owner_change(self, session_id: str, payload: dict[str, Any], source_ref: str,
                     limits: dict[str, Any] | None = None) -> list[str]:
        """An ``owner.changed`` event: the new price and the new rule, from the event itself (the pages keep the old one).
        Before its effective day the old entry stays current. Returns what changed, in words. ``limits``: the numbers a
        reader found in the new rule."""
        now, day = self.store.now(session_id), self.store.day(session_id)
        first = payload.get("effective_day")
        effective = now + (first - day) * DAY if isinstance(first, (int, float)) and first > day else 0.0
        text, said = json.dumps(payload, ensure_ascii=False), []
        with self.store.tx():
            entry = self.meant_product(session_id, payload)
            for name, cents in payload.items():
                offer_id = re.fullmatch(r"new_(?:(\w+)_)?price_cents", name)
                if not offer_id or not isinstance(cents, int) or cents <= 0:
                    continue
                body = copy.deepcopy(entry.body) if entry else None
                about = offer_id[1] or ("pilot" if "pilot" in str(payload.get("new_rule") or "").lower() else None)
                offer = body and _offer_named(body, about)
                if not body or not offer:
                    if entry:  # a price of it moved and we cannot tell which one: the old ones may be stale, so none is used
                        self.broken[session_id, "product", entry.id] = "the owner changed a price and did not say of which offer"
                    said.append(f"{name}={cents} fits no offer we hold: ask the owner" + (f"; {entry.id} is not quoted until then" if entry else ""))
                    continue
                offer.update(price_cents=cents, quote=f'"{name}": {cents}')
                self._save_change(session_id, entry, body, f"{source_ref}: {offer['id']} price", text, effective)
                said.append(f"{entry.id} {offer['id']} is now {cents} cents")
                entry = self.find(session_id, "product", entry.id, latest=True)
            if payload.get("new_rule"):
                rule = str(payload["new_rule"])
                added = self.add_rule(session_id, rule, source_ref, text, limits, sets=True, effective=effective, by="owner")
                said.append(f"new rule: {added}")
                if not any(re.fullmatch(r"new_(?:\w+_)?price_cents", name) for name in payload):
                    said += self._price_in_words(session_id, entry, rule, source_ref, text, effective)
        return said

    def meant_product(self, session_id: str, payload: dict[str, Any]) -> Entry | None:
        """The product of a change: by its id, by its name in the new rule, or the only one we sell."""
        if payload.get("product_id"):
            return self.find(session_id, "product", str(payload["product_id"]))
        live, rule = self.live_products(session_id), str(payload.get("new_rule") or "").lower()
        named = [p for p in live if p.id.lower() in rule or p.body["name"].lower() in rule]
        return next(iter(named if len(named) == 1 else live if len(live) == 1 else []), None)

    def _save_change(self, session_id: str, old: Entry, body: dict[str, Any], why: str, text: str, effective: float) -> None:
        body["version"] += 1
        body["lineage"].append({"version": body["version"], "by": "owner", "at": f"virtual day {self.store.day(session_id)}",
                                "why": why})
        # evidence was checked when the claims came in, and they did not change: keep that text next to the new one
        kept = self.store.run("SELECT source_text FROM entries WHERE session_id=? AND kind='product' AND id=? ORDER BY n DESC "
                              "LIMIT 1", session_id, old.id)[0][0]
        self.put(session_id, "product", body, source_ref=why, source_text=f"{kept}\n{text}", effective=effective)

    def _price_in_words(self, session_id: str, entry: Entry | None, rule: str, source_ref: str, text: str, effective: float) -> list[str]:
        """The owner may put a new price only in the sentence: "pilot price is $4,500 (450000 cents)"."""
        cents = {int(n.replace(",", "")) for n in re.findall(r"(\d[\d,]*)\s*cents", rule)} or \
                {round(float(n.replace(",", "")) * 100) for n in re.findall(r"\$\s?(\d[\d,]*(?:\.\d\d)?)", rule)}
        if not entry or not cents or not re.search(r"\bprice|\bcosts?\b", rule, re.I):
            return []
        offer = _offer_named(body := copy.deepcopy(entry.body), "pilot" if "pilot" in rule.lower() else None)
        if len(cents) != 1 or not offer:  # we know that a price moved and not to what: quote nothing for this product
            self.broken[session_id, "product", entry.id] = "the owner changed a price in words we could not read for certain"
            return [f"{entry.id} is not quoted until you tell us the new price: {rule[:120]}"]
        offer.update(price_cents=(new := cents.pop()), quote=rule)
        self._save_change(session_id, entry, body, f"{source_ref}: {offer['id']} price", text, effective)
        return [f"{entry.id} {offer['id']} is now {new} cents"]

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
        old = self.get(session_id, "product", product_id)
        body = copy.deepcopy(old.body)
        body["approved_discounts"] = [d for d in body.get("approved_discounts", []) if d["id"] != discount["id"]] + [discount]
        self._save_change(session_id, old, body, f"approval {discount['approval_id']}", json.dumps(discount), 0.0)
        return str(discount["id"])

    # -- reading ------------------------------------------------------------------------------------
    def find(self, session_id: str, kind: str, entry_id: str, latest: bool = False) -> Entry | None:
        """The version in force at the session's virtual time (``latest``: also one that starts later)."""
        upto = float("inf") if latest else self.store.now(session_id)
        rows = self.store.run("SELECT hash, body, source_ref FROM entries WHERE session_id=? AND kind=? AND id=? AND "
                              "effective<=? ORDER BY n DESC LIMIT 1", session_id, kind, entry_id, upto)
        return Entry(kind, entry_id, rows[0][0], json.loads(rows[0][1]), rows[0][2]) if rows else None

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


def _offer_named(body: dict[str, Any], name: str | None) -> dict[str, Any] | None:
    """"pilot" -> the offer with that id, or whose id holds the word. No name: the only offer that has a price."""
    offers = body["offers"]
    if name is None:
        priced = [o for o in offers if o["price_cents"] is not None] or offers
        return priced[0] if len(priced) == 1 else None
    exact = [o for o in offers if o["id"] == name]
    near = [o for o in offers if name in re.split(r"[^a-z0-9]+", o["id"])]
    return (exact or near)[0] if exact or len(near) == 1 else None
