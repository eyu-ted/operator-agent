"""One agent with every tool, in place of our five: the other side of the comparison. Written from the five records themselves, so that it
gets the same instructions, the same tools, the same context parts and the same model, and changes when they do.

The rule book, the gate, the guard and the executor stay as they are: what differs is only who decides and how much it reads.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

FIVE = ("lead", "research", "outreach", "conversation", "pilot")
WHEN = {"lead": 'The task says "session.started" or "tick": you plan', "research": 'The task says "Look at this company"', "outreach": 'The task says "Write the first message" or "Write the follow-up"',
        "conversation": 'The task says "Answer the mail", "Tell them what was decided" or "Book the call"', "pilot": 'The task says "Tell the customer what changed"'}


def record(agents: Path) -> dict[str, Any]:
    five = {n: yaml.safe_load((agents / f"{n}.yaml").read_text(encoding="utf-8")) for n in FIVE}
    tools: dict[str, str] = {}
    parts: dict[str, dict[str, Any]] = {}
    for body in five.values():
        tools.update(body["tools"])
        for p in body["context"]["parts"]:
            old = parts.get(p["source"], p)
            parts[p["source"]] = {"source": p["source"], "max_tokens": max(p["max_tokens"], old["max_tokens"]), **({"must_keep": True} if p.get("must_keep") or old.get("must_keep") else {})}
    said = "\n".join(f"{WHEN[n]}:\n" + _own(five[n]["instructions"]) for n in FIVE)
    return {"id": "solo", "version": 1, "extends": "_base", "role": "Does everything: plans, looks at companies, writes first messages and follow-ups, answers mails and follows orders.",
            "goal": {"text": "Good teams get a true and useful answer and agree to a call.", "measure": "Owner's targets reached."},
            "instructions": "You are the only agent that works for [[owner]]. How messages sound: [[voice]]\nSign with \"[[owner]]'s team\", never as [[owner]].\nThe owner's goal: [[goal]]\n"
                            "Which part below holds depends on the task you are given.\n" + said,
            "model": {"role": "writer", "max_tokens": 1600, "max_turns": 7, "max_redrafts": 3, "daily_tokens": 400000, "daily_cost_usd": 1.0},
            "tools": tools, "context": {"budget_tokens": sum(p["max_tokens"] for p in parts.values()), "parts": list(parts.values()), "keep_out": ["other_prospects"]},
            "memory": {"reads": ["prospect", "work", "business"], "writes": ["prospect", "work"]}, "triggers": list(dict.fromkeys(t for b in five.values() for t in b["triggers"])),
            "skills": list(dict.fromkeys(s for b in five.values() for s in b.get("skills", []))),
            "lineage": [{"version": 1, "by": "evals/single.py", "at": "2026-12-26", "why": "only for the comparison with several agents", "evals_passed": []}]}


def _own(text: str) -> str:
    """Without the lines that say who the agent is and how it signs: the one agent has them once."""
    lines = [x for x in text.strip().splitlines() if not re.match(r"\s*(?:You are the \w+ agent|Sign with|The owner's goal:)", x) or "never write to a prospect" in x]
    return "\n".join(f"  {x}" for x in (re.sub(r"^You are the \w+ agent of a small team that works for \[\[owner\]\]\. ?", "", x) for x in lines) if x.strip())


def write(agents: Path) -> None:
    body = record(agents)
    for name in FIVE:
        (agents / f"{name}.yaml").unlink()
    (agents / "solo.yaml").write_text(yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=160), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    print(yaml.safe_dump(record(Path(__file__).resolve().parent.parent / "registry" / "agents"), sort_keys=False, allow_unicode=True, width=160))
