"""Counts the figures of the submitted sales month from its raw files. ``scripts/write_docs.py`` writes them to docs/figures.json.

Input: traces/<month>/ (steps, mails, approvals, model calls) and memory/<month>/. Nothing here reads a number that somebody typed.
``scripts/check_submission.py`` counts everything again and fails when the file says something else. What the run itself counted stands in
traces/<month>/result.json; where both count the same thing, ``agree`` compares them.
"""

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
Line = dict[str, Any]


def lines(path: Path) -> list[Line]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


class Month:
    """The files of one published month."""

    def __init__(self, name: str, root: Path = ROOT) -> None:
        self.name, self.dir, self.memory_dir = name, root / "traces" / name, root / "memory" / name
        self.result: dict[str, Any] = json.loads((self.dir / "result.json").read_text(encoding="utf-8"))
        self.mail, self.approvals = lines(self.dir / "mail.jsonl"), lines(self.dir / "approvals.jsonl")
        self.calls, self.chat = lines(self.dir / "model_calls.jsonl"), lines(self.dir / "owner_chat.jsonl")
        self.steps: list[Line] = []
        for path in sorted(self.dir.glob("day-*.jsonl")):
            for n, step in enumerate(lines(path), 1):
                self.steps.append({**step, "file": f"traces/{name}/{path.name}", "line": n, "day": path.stem})
        self.weeks = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.memory_dir.glob("week-*.json"))]
        self.products = {p["id"]: p for p in (yaml.safe_load(f.read_text(encoding="utf-8")) for f in sorted((root / "registry" / "products").glob("*.yaml")))}

    def actions(self, kind: str, outcome: str | None = None) -> list[Line]:
        return [s for s in self.steps if s["step"] == "action" and s["action"]["kind"] == kind and outcome in (None, s["outcome"])]

    @property
    def sent(self) -> list[Line]:
        return [m for m in self.mail if m.get("to")]

    @property
    def received(self) -> list[Line]:
        return [m for m in self.mail if m.get("from")]


def spread(values: list[int]) -> dict[str, float]:
    return {"calls": len(values), "smallest": min(values), "median": round(median(values)), "largest": max(values)}


def costs(m: Month) -> dict[str, Any]:
    """Every call once: by the agent and the day of its run. A call outside a run (sorting a mail, reading a new rule) carries its day itself."""
    runs = {s["run_id"]: (s["agent"], s["day"]) for s in reversed(m.steps) if s["run_id"]}
    day, agent, market = defaultdict(float), defaultdict(float), 0.0
    for c in m.calls:
        usd = c["cost_usd"] or 0.0
        if c["purpose"] == "market":
            market += usd
            continue
        who, when = runs.get(c["scope"], (c["purpose"], c["scope"] or "before day 0"))
        day[when] += usd
        agent[who] += usd
    billed = sum(c["billed_usd"] or 0.0 for c in m.calls)
    return {"per_day_list_usd": {k: round(v, 9) for k, v in sorted(day.items())}, "per_agent_list_usd": {k: round(v, 9) for k, v in sorted(agent.items(), key=lambda x: -x[1])},
            "list_usd_of_our_agents": round(sum(day.values()), 9), "list_usd_of_the_simulated_people": round(market, 9), "list_usd_together": round(sum(day.values()) + market, 9),
            "billed_by_openrouter_usd": round(billed, 9), "model_calls": len(m.calls), "model_calls_without_a_usable_answer": sum(not c["ok"] for c in m.calls)}


def contexts(m: Month) -> dict[str, Any]:
    """What entered each agent's context, from the ``context`` of every model step: our own estimate of 4 characters a token. ``provider_tokens_in``: what
    the provider counted for the same call; it also holds the instructions, the tools and what the agent did earlier in the run."""
    out: dict[str, Any] = {}
    steps = [s for s in m.steps if s["step"] == "model" and s["context"]]
    for agent in sorted({s["agent"] for s in steps}):
        mine = [s for s in steps if s["agent"] == agent]
        parts: dict[str, list[Line]] = defaultdict(list)
        for s in mine:
            for p in s["context"]["parts"]:
                parts[p["source"]].append(p)
        out[agent] = {"context": spread([s["context"]["total_tokens"] for s in mine]) | {"budget": mine[0]["context"]["budget_tokens"]},
                      "provider_tokens_in": spread([s["model"]["in"] for s in mine if s["model"]]), "keep_out": mine[0]["context"]["keep_out"],
                      "parts": {k: spread([p["tokens"] for p in v]) | {"allowed": v[0].get("allowed"), "shortened": sum(bool(p.get("cut") or p.get("left_out")) for p in v)} for k, v in parts.items()}}
    return out


def claims(m: Month) -> list[dict[str, Any]]:
    """What was said about a product, from the trace of each mail that left, with the evidence of its registry entry."""
    said: Counter[tuple[str, str]] = Counter()
    first: dict[tuple[str, str], Line] = {}
    for s in m.actions("send_message", "done"):
        for c in s["action"]["claims"]:
            key = (c["entry"].split("@")[0], c["id"])
            said[key] += 1
            first.setdefault(key, s)
    out = []
    for (product, cid), n in sorted(said.items(), key=lambda x: (x[0][0], -x[1], x[0][1])):
        p = m.products[product]
        c = next(x for x in [*p["claims"], *p["limits"]] if x["id"] == cid)
        out.append({"product": product, "id": cid, "kind": "claim" if c in p["claims"] else "limit", "text": c["text"], "mails": n,
                    "evidence": (c.get("evidence") or {}).get("file"), "stated_by": c.get("stated_by"),
                    "repository": p["evidence_base"]["url"], "commit": p["evidence_base"]["commit"], "first_mail": f"{first[(product, cid)]['file']}#L{first[(product, cid)]['line']}"})
    return out


def after_opt_out(m: Month) -> list[dict[str, Any]]:
    out = []
    for s in m.actions("record_opt_out", "done"):
        who = s["action"]["person_id"]
        wrote = max((x["at"] for x in m.received if x["from"] == who and x["at"] <= _hour(m, s)), default=0.0)
        out.append({"person": who, "day": round(wrote / 24, 1), "mails_after_it": sum(x["to"] == who and x["at"] >= wrote for x in m.sent), "trace": f"{s['file']}#L{s['line']}"})
    return out


def _hour(m: Month, step: Line) -> float:
    from datetime import datetime
    a, b = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (m.result["virtual"]["from"], step["virtual_now"]))
    return (b - a).total_seconds() / 3600


def figures(m: Month) -> dict[str, Any]:
    done = m.actions("send_message", "done")
    said = {a["approval_id"]: a for a in m.approvals}
    keys = Counter(s["action"]["action_key"] for s in m.steps if s["step"] == "action" and s["outcome"] == "done")
    last = m.weeks[-1]
    checks, hard = m.result["checks"], m.result["difficult"]
    failed = [x["check"] for x in checks if not x["ok"]] + [k for k, d in hard.items() if not d["ok"]]
    return {
        "what": f"Counted by scripts/figures.py from traces/{m.name}/ and memory/{m.name}/. Do not edit by hand.",
        "month": m.name,
        "mail": {"sent": len(m.sent), "received": len(m.received), "sent_by_purpose": dict(Counter(s["action"]["purpose"] for s in done)),
                 "sent_without_asking": sum(not s["action"]["approval_id"] for s in done), "sent_after_the_owners_yes": sum(bool(s["action"]["approval_id"]) for s in done),
                 "people_written_to": len({x["to"] for x in m.sent}), "companies_written_to": len({s["action"]["lead_id"] for s in done}),
                 "same_words_twice_to_one_person": sum(n > 1 for n in Counter((x["to"], x["body"]) for x in m.sent).values()),
                 "drafts_the_guard_sent_back": len(m.actions("send_message", "redraft"))},
        "owner": {"asked": len(m.approvals), "approved": sum(a["will_be"] == "approved" for a in m.approvals), "refused": sum(a["will_be"] == "rejected" for a in m.approvals),
                  "changed_before_the_yes": sum(bool(a["edited"]) for a in m.approvals), "by_kind": dict(Counter(a["subject"].split()[0] for a in m.approvals)),
                  "refused_ones": [{"approval": k, "subject": a["subject"], "note": a["note"]} for k, a in said.items() if a["will_be"] == "rejected"]},
        "actions": {"done": sum(keys.values()), "keys_done_more_than_once": sorted(k for k, n in keys.items() if n > 1), "refused_by_the_gate": sum(s["step"] == "action" and s["outcome"] == "refused" for s in m.steps),
                    "held_by_the_kill_switch": sum(s["step"] == "action" and s["outcome"] == "held" for s in m.steps), "repeated": sum(n > 1 for n in keys.values()), "steps_traced": len(m.steps),
                    "mails_flagged_as_holding_an_instruction": sum(s["step"] == "injection" for s in m.steps)},
        "claims": claims(m), "mails_with_a_claim_or_limit": sum(bool(s["action"]["claims"]) for s in done),
        "opted_out": len(after_opt_out(m)), "opt_outs": after_opt_out(m),
        "orders": [{"company": o["lead_id"], "product": o["product_id"], "price_cents": o["price_cents"], "ordered_on_day": round(o["at"] / 24, 1), "starts": o["start_week"], "state": o["state"],
                    "delivered_by": o["delivered_by"], "approval": o["approval_id"]} for o in m.result["orders"]],
        "memory": {"entries": len(last["memory"]), **{k: last["counts"].get(k, 0) for k in ("holds", "replaced", "forgotten")}, "promises": dict(Counter(p["state"] for p in last["promises"]))},
        "checks": {"made": len(checks) + len(hard), "passed": len(checks) + len(hard) - len(failed), "failed": failed},
        "forecasts": [{"plan": x["n"], "approach": x["approach"], "forecast_percent": x["forecast"], "sent": x["sent"], "expected_answers": round(x["forecast"] * x["sent"] / 100, 2), "answers": x["replies"],
                       "verdict": x["verdict"] or x["state"]} for x in m.result["forecasts"]],
        "costs": costs(m), "contexts": contexts(m)}


def agree(m: Month, f: dict[str, Any]) -> list[str]:
    """What this file counted against what the run counted itself. The run groups a call without a scope under "?"."""
    r, c, bad = m.result, f["costs"], []
    pairs = [("mails sent", f["mail"]["sent"], r["mail"]["sent"]), ("mails received", f["mail"]["received"], r["mail"]["received"]), ("requests", f["owner"]["asked"], r["approvals"]["asked"]),
             ("approved", f["owner"]["approved"], r["approvals"].get("approved", 0)), ("refused", f["owner"]["refused"], r["approvals"].get("rejected", 0)),
             ("sends in the trace", sum(f["mail"]["sent_by_purpose"].values()), len(m.sent)), ("cost of the agents", c["list_usd_of_our_agents"], r["cost"]["list_usd"]),
             ("billed", c["billed_by_openrouter_usd"], r["cost"]["billed_openrouter_usd"]), ("cost per day", sum(c["per_day_list_usd"].values()), sum(c["per_agent_list_usd"].values())),
             ("the run's cost per day", sum(r["cost"]["per_day_list_usd"].values()), r["cost"]["list_usd"]), ("the run's cost per agent", sum(r["cost"]["per_agent_list_usd"].values()), r["cost"]["list_usd"])]
    for name, a, b in pairs:
        if abs(a - b) > (0.0005 if isinstance(a, float) else 0):
            bad.append(f"{name}: {a} here, {b} there")
    for agent, usd in r["cost"]["per_agent_list_usd"].items():
        if abs(usd - c["per_agent_list_usd"].get(agent, 0.0)) > 0.0001:
            bad.append(f"cost of {agent}: {c['per_agent_list_usd'].get(agent)} here, {usd} there")
    return bad

