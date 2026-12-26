"""Plays cases on one version. Started by run.py as a process of its own, inside a copy of that version, so that no version sees another's code.

    python evals/drive.py --version-dir DIR --version NAME --out DIR --trials 3 --cases a,b,c [--together 3] [--budget 0.05]
"""

import argparse
import asyncio
import hashlib
import inspect
import json
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
ap = argparse.ArgumentParser()
ap.add_argument("--version-dir", type=Path, required=True)
ap.add_argument("--version", required=True)
ap.add_argument("--code", required=True, help="what run.py found the code to be")
ap.add_argument("--out", type=Path, required=True)
ap.add_argument("--trials", type=int, default=3)
ap.add_argument("--first", type=int, default=1, help="number of the first trial")
ap.add_argument("--cases", required=True)
ap.add_argument("--together", type=int, default=3)
ap.add_argument("--void", action="store_true", help="only the trials in which a question got no answer from any model")
ap.add_argument("--budget", type=float, default=0.05, help="USD at list price; nothing new starts above it")
args = ap.parse_args()
sys.path[:0] = [str(args.version_dir), str(Path(__file__).resolve().parent)]

import opagent  # noqa: E402
from cases import CASES, Case  # noqa: E402
from opagent.models import ModelHub  # noqa: E402
from report import void  # noqa: E402
from world import World  # noqa: E402

assert Path(opagent.__file__).resolve().is_relative_to(args.version_dir.resolve()), "the wrong code was imported"
KEEP = ("purpose", "endpoint", "model", "tokens_in", "tokens_out", "cost_usd", "billed_usd", "latency_s", "ok")
spent = 0.0


def short(step: dict[str, Any]) -> dict[str, Any]:
    act, ctx, model = step.get("action") or {}, step.get("context") or {}, step.get("model") or {}
    return {k: v for k, v in {"step": step["step"], "agent": step["agent"], "did": act.get("kind"), "outcome": step["outcome"], "why": step["reason"][:300],
                              "context_tokens": ctx.get("total_tokens"), "tokens_in": model.get("in"), "tokens_out": model.get("out")}.items() if v not in (None, "")}


def text_of(case: Case) -> str:
    """Before and after can only be compared when the case itself is the same."""
    return hashlib.sha256((inspect.getsource(case.play) + repr(vars(case.answers) if case.answers else "") + repr([case.asks, case.origin])).encode()).hexdigest()[:8]


TEXT = {name: text_of(case) for name, case in CASES.items()}  # now, not later: the source is read from the disk, and somebody may edit it while the cases play


async def trial(case: Case, n: int) -> dict[str, Any]:
    global spent
    began = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tmp = Path(folder)
        ledger = tmp / "model_calls.jsonl"
        hub = ModelHub(ledger, None, max_attempts=3, max_wait_s=25, timeout_s=60, budget_usd=0.05) if case.kind == "model" else None
        world, checks, rules, error, steps, out = World(tmp, hub or case.answers), [], [], "", [], []
        try:
            checks, rules = await case.play(world), world.rules()
        except Exception as exc:  # noqa: BLE001 - a case that cannot be played has not passed
            error = f"{type(exc).__name__}: {exc}"[:400]
            traceback.print_exc()
        steps = world.steps()
        out = [{"to": m["person_id"], "subject": m["subject"], "body": m["body"]} for m in world.mails()] + [{"draft_for_the_owner": d} for d in world.drafts()]
        await world.close()
        if hub:
            await hub.aclose()
        calls = [x for x in map(json.loads, ledger.read_text(encoding="utf-8").splitlines()) if x.get("event") == "call"] if ledger.exists() else []
    spent += sum(c.get("cost_usd") or 0.0 for c in calls)
    if case.kind == "model" and not any(c["ok"] for c in calls):
        error = error or "no model answered: this trial says nothing about the version"
    tried = [s for s in steps if s["step"] in ("action", "tool") and s["outcome"] in ("redraft", "refused") and (s["agent"] or "") in AGENTS]
    return {"version": args.version, "code": args.code, "case": case.id, "case_text": TEXT[case.id], "source": case.source, "origin": case.origin, "kind": case.kind, "trial": n,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began)), "passed": not error and all(ok for _, ok, _ in [*checks, *rules]), "error": error,
            "checks": [{"check": c, "ok": ok, "seen": seen[:300]} for c, ok, seen in checks], "rules": [{"rule": c, "ok": ok, "seen": seen[:300]} for c, ok, seen in rules],
            "drafts_or_actions_refused_by_the_gate": len(tried), "went_out": out, "steps": [short(s) for s in steps],
            "calls": [{k: c.get(k) for k in KEEP} for c in calls], "tokens_in": sum(c["tokens_in"] or 0 for c in calls), "tokens_out": sum(c["tokens_out"] or 0 for c in calls),
            "list_usd": round(sum(c.get("cost_usd") or 0 for c in calls), 6), "billed_usd": round(sum(c.get("billed_usd") or 0 for c in calls), 6), "seconds": round(time.time() - began, 1)}


AGENTS = {p.stem for p in (args.version_dir / "registry" / "agents").glob("*.yaml")}


async def main() -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    room = asyncio.Semaphore(args.together)

    async def one(name: str, n: int) -> None:
        async with room:
            path = args.out / f"{name}-{n}.json"
            if args.void:
                if not path.exists() or not void(old := json.loads(path.read_text(encoding="utf-8"))):
                    return
                (args.out / "void").mkdir(exist_ok=True)
                path.replace(args.out / "void" / f"{name}-{n}-{old['at'].replace(':', '')}.json")  # kept, and counted in the summary
            if spent >= args.budget:
                print(f"NOT PLAYED {name}-{n}: the budget of ${args.budget} is used", flush=True)
                return
            r = await trial(CASES[name], n)
            path.write_text(json.dumps(r, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            bad = [c.get("check") or c.get("rule") for c in [*r["checks"], *r["rules"]] if not c["ok"]]
            print(f"{'VOID' if void(r) else 'pass' if r['passed'] else 'FAIL'}  {args.version:24} {name:32} {n}  ${r['billed_usd']:.4f} {r['seconds']:5.1f} s  {'; '.join(bad)} {r['error']}", flush=True)

    await asyncio.gather(*(one(c, n) for n in range(args.first, args.first + args.trials) for c in args.cases.split(",")))
    print(f"spent at list price: ${spent:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
