"""The made-up market from start to stop, with real models. ``python scripts/rehearse.py [--out DIR] [--ask-seconds 20]``

Prints how each event was answered, then every check. Writes the messages, the checks and the cost to DIR (default:
data/rehearsals/<time>, git-ignored). Needs the model keys in .env; no Sim Hours call is made.
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opagent.config import load_settings  # noqa: E402
from opagent.frontdoor import FrontDoor, Session  # noqa: E402
from opagent.models import ModelHub  # noqa: E402
from opagent.policy import Action  # noqa: E402
from opagent.services.rehearsal import PretendMarket, judge, load, play  # noqa: E402
from opagent.services.simhours import SimHours  # noqa: E402
from opagent.session import market_operator  # noqa: E402
from opagent.store import Store  # noqa: E402

RUN = "rehearsal"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--ask-seconds", type=float, default=0.0)
    ap.add_argument("--budget", type=float, default=0.15)
    args = ap.parse_args()
    out = args.out or load_settings().data_dir / "rehearsals" / time.strftime("%m%d-%H%M%S")
    load_settings()
    out.mkdir(parents=True, exist_ok=True)
    script = load(args.script) if args.script else load()
    market = PretendMarket(script, ask_seconds=args.ask_seconds)
    hub = ModelHub(out / "model_calls.jsonl", out / "model_io.jsonl", max_attempts=3, max_wait_s=25, timeout_s=40, budget_usd=args.budget)
    store = Store(out / "s.sqlite3")

    def harness() -> tuple[Any, FrontDoor]:
        op = market_operator(store, out / "traces", hub, lambda s: SimHours(market, script["client_name"]).open(), wait_s=0.2, look_every=0.5)
        return op, FrontDoor(store, op, log_path=out / "front.jsonl")

    async def again() -> FrontDoor:
        """What is left after a crash: the files. The door key is encrypted for Windows and tested on its own, so it is handed over here."""
        nonlocal op, front, store
        held = front.sessions[RUN]
        for task in [*op.tasks, op.watching]:
            task.cancel()
        await asyncio.gather(*op.tasks, op.watching, return_exceptions=True)
        store.close()
        store = Store(out / "s.sqlite3")
        op, front = harness()
        front.sessions[RUN] = Session(RUN, RUN, None, None, held.virtual_now, script["client_name"], held.doors, {})
        await op.go_back_in(front.sessions[RUN])
        return front

    op, front = harness()
    log = await play(front, market, RUN, say=lambda line: print(line, flush=True), again=again)
    limits = op.gate.policy.limits(Action("tick", RUN, "heartbeat"))
    checks = judge(market, limits, log)
    calls = [json.loads(x) for x in (out / "model_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    calls = [c for c in calls if c.get("event") == "call"]
    cost = {"calls": len(calls), "failed": sum(not c["ok"] for c in calls), "list_usd": round(sum(c["cost_usd"] for c in calls), 5),
            "billed_openrouter_usd": round(sum(c["billed_usd"] or 0 for c in calls), 5)}
    (out / "result.json").write_text(json.dumps({"checks": checks, "cost": cost, "log": log, "sent": market.sent, "posts": market.posts, "asked": market.asked,
                                                 "orders": market.orders, "bookings": market.bookings, "quotes": market.quotes, "leads": market.leads,
                                                 "writes": market.writes, "limits": limits}, indent=1, ensure_ascii=False), encoding="utf-8")
    for name, ok, seen in checks:
        print(f"{'pass' if ok else 'FAIL'}  {name:38} {seen}")
    print("cost:", cost, "\nfiles:", out)
    left = [t for t in (*op.tasks, op.watching) if t]
    for task in left:
        task.cancel()
    await asyncio.gather(*left, return_exceptions=True)  # the watcher reads the database that is closed next
    await hub.aclose()
    store.close()
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
