"""Four weeks of selling in our own market. ``python scripts/sales_run.py [--offline] [--out DIR] [--budget 0.25]``

    --offline   fixed answers instead of models: no network, no cost, about a minute
    --publish   copy what may be public to traces/<name>/ and memory/<name>/ when the run is over

The run is a child process. The owner's script kills it in the middle of a send; this process then starts it again, as a service
manager would. After a power cut, the same command with the same --out goes on where it was.
"""

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opagent import models, salesreport  # noqa: E402
from opagent.awake import keep_awake  # noqa: E402
from opagent.config import ROOT, load_settings  # noqa: E402
from opagent.frontdoor import FrontDoor, Session  # noqa: E402
from opagent.services.offline import OfflineModel  # noqa: E402
from opagent.services.sandbox import Month, OwnServices, Sandbox, load, until_idle, voice_of  # noqa: E402
from opagent.session import business_operator  # noqa: E402
from opagent.store import Store  # noqa: E402

RUN, CRASHED = "sales-month", 42


async def child(out: Path, offline: bool, budget: float) -> int:
    settings = load_settings()
    assert settings
    began_again = (out / "market.json").exists()
    market = Sandbox(*load(), out / "market.json")
    spent = salesreport.spent(out)
    hub: Any = OfflineModel() if offline else models.ModelHub(out / "model_calls.jsonl", out / "model_io.jsonl", max_attempts=3, max_wait_s=25, timeout_s=60,
                                                              budget_usd=max(0.001, budget - spent))
    store = Store(out / "s.sqlite3")

    async def connect(session: Session) -> OwnServices:
        return await OwnServices(market, market.owner["company"]).open()  # type: ignore[return-value]

    op = business_operator(store, out / "traces", hub, connect, wait_s=0.0 if offline else 0.2, look_every=3600.0, answer_within=600.0)
    front = FrontDoor(store, op, log_path=out / "front.jsonl")
    month = Month(front, market, store, RUN, idle=lambda: until_idle(op), release=store.resume, voice=None if offline else voice_of(hub), say=lambda line: print(line, flush=True),
                  on_week=lambda week: salesreport.snapshot(store, RUN, week, out / "memory"))
    if began_again:
        print(f"started again at day {market.now / 24:.1f}: everything needed was on disk", flush=True)
        front.sessions[RUN] = Session(RUN, RUN, None, None, month.virtual(), market.owner["company"], [], {})
        await op.go_back_in(front.sessions[RUN])
        await until_idle(op)
        for item in store.unanswered():
            store.answers[item["message_id"]] = await front.handle(item)
            await until_idle(op)
    if store.event(RUN, "session-started") is None:
        await month.begin()
    await month.play()
    if op.watching:
        op.watching.cancel()
        await asyncio.gather(op.watching, return_exceptions=True)
    await hub.aclose()
    result = salesreport.result(store, market, RUN, out, offline=offline)
    (out / "result.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    store.close()
    print(salesreport.words(result), flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--budget", type=float, default=0.25, help="USD at list price for the whole run")
    ap.add_argument("--publish", metavar="NAME")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    out = (args.out or load_settings().data_dir / "sales" / time.strftime("%m%d-%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.child:
        return asyncio.run(child(out, args.offline, args.budget))
    command = [sys.executable, str(Path(__file__).resolve()), "--child", "--out", str(out), "--budget", str(args.budget), *(["--offline"] if args.offline else [])]
    print(keep_awake(), flush=True)  # a month with real models takes most of an hour, and a sleeping PC stops it
    for _ in range(5):
        code = subprocess.run(command, cwd=ROOT).returncode  # noqa: S603
        if code != CRASHED:
            break
        print("the process was killed in the middle of a send; starting it again", flush=True)
    if code == 0 and args.publish:
        for path in salesreport.publish(out, args.publish):
            print("published", path)
    print("files:", out)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
