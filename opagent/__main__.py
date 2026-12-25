"""Start the harness: ``python -m opagent --mode probe`` (reads .env, connects out to the relay).

``--mode agents`` runs the agent system. It needs opagent/services/simhours.py (Phase 3) and says so while that is missing.

It stops by itself when the run ends (``--stay`` keeps it answering), or cleanly with Ctrl+C or a ``STOP`` file in the
data folder. ``--stop`` and ``--resume`` are the owner's kill switch and its release; both work while it runs.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import sys
import time
from typing import Any

from opagent.awake import keep_awake
from opagent.config import Settings, load_settings
from opagent.doorkey import DoorKey
from opagent.frontdoor import FrontDoor
from opagent.lock import AlreadyRunning, SingleInstance
from opagent.probe import Probe
from opagent.relay import RelayWorker
from opagent.store import Store


def make_handler(mode: str, settings: Settings, store: Store, over: asyncio.Event) -> Any:
    """The SessionHandler for a mode. ``over`` is set when the run has ended."""
    raw = settings.data_dir / "raw"
    if mode == "probe":
        return Probe(raw, store.stopped, on_end=lambda why: over.set())
    from opagent.models import ModelHub
    from opagent.registry import Registry
    from opagent.services import simhours  # type: ignore[attr-defined]  # Phase 3
    from opagent.session import Operator
    from opagent.trace import Tracer

    hub = ModelHub(raw / "model_calls.jsonl")
    return Operator(store, Registry(store), Tracer(store, settings.data_dir / "traces"), hub, simhours.connect,
                    intake=simhours.intake, door_key=DoorKey(settings.data_dir / "door.bin"), on_end=lambda why: over.set())


async def serve(settings: Settings, store: Store, *, mode: str = "probe", stay: bool, grace_s: float) -> str:
    raw = settings.data_dir / "raw"
    over = asyncio.Event()
    handler = make_handler(mode, settings, store, over)
    door = FrontDoor(store, handler, log_path=raw / "frontdoor.jsonl")
    worker = RelayWorker(door, settings.relay_url, settings.relay_key, log_path=raw / "relay.jsonl",
                         pollers=settings.relay_pollers, answers=store.answers,
                         ack_tools={"start_session", "deliver"})  # both may take longer than the relay's 30 s
    restored = await handler.restore() if hasattr(handler, "restore") else None
    if restored is not None:  # the last process died during a run: go back in and answer what it left
        door.sessions[restored.session_id] = restored
        await worker.redo([i for i in store.unanswered() if i.get("run_id") == restored.session_id])
    task = asyncio.create_task(worker.run())
    stop_file = settings.data_dir / "STOP"
    why = "relay worker ended"
    ended_at = None
    while not task.done():
        await asyncio.sleep(0.5)
        if stop_file.exists():
            stop_file.unlink()
            why = "STOP file"
            break
        if over.is_set() and not stay:
            ended_at = ended_at or time.time()
            if time.time() - ended_at > grace_s:  # answer what is still in the inbox, then go
                why = f"run ended: {handler.ended}"
                break
    await worker.stop()
    await asyncio.wait({task}, timeout=worker.wait_s + 25)  # the open long-poll ends first, so no item is lost
    for t in list(worker.inflight.values()):
        await asyncio.wait({t}, timeout=20)
    for t in list(handler.tasks):
        t.cancel()
    task.cancel()
    return why


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="opagent")
    ap.add_argument("--mode", choices=["probe", "agents"], default="probe")
    ap.add_argument("--stay", action="store_true", help="keep answering after a run ends")
    owner = ap.add_mutually_exclusive_group()
    owner.add_argument("--stop", action="store_true", help="the owner's kill switch: block every action, also in a "
                                                           "harness that is running, then exit")
    owner.add_argument("--resume", action="store_true", help="the owner's resume: clear the stop flags, then exit")
    args = ap.parse_args(argv)
    settings = load_settings()
    if args.stop or args.resume:  # these work next to a running harness: it reads the flags from the same file
        store = Store(settings.data_dir / "opagent.sqlite3")
        if args.stop:
            store.stop(None, "owner")
        print("stopped: no action until --resume" if args.stop else f"resumed: {store.resume()} stop flag(s) cleared")
        store.close()
        return 0
    if not (settings.relay_url and settings.relay_key):
        print("SIMHOURS_RELAY_URL and SIMHOURS_RELAY_KEY must be set in .env")
        return 2
    if args.mode == "agents" and importlib.util.find_spec("opagent.services.simhours") is None:
        print("--mode agents needs opagent/services/simhours.py, the Sim Hours adapter (Phase 3)")
        return 2
    try:
        lock = SingleInstance(settings.data_dir / "opagent.lock")
    except AlreadyRunning as exc:
        print(exc)
        return 3
    (settings.data_dir / "STOP").unlink(missing_ok=True)  # left over from an earlier run
    store = Store(settings.data_dir / "opagent.sqlite3")
    try:
        print(keep_awake(), flush=True)
        print(f"mode {args.mode}, PID {os.getpid()}: polling the relay", flush=True)
        try:
            why = asyncio.run(serve(settings, store, mode=args.mode, stay=args.stay, grace_s=20))
        except KeyboardInterrupt:
            why = "Ctrl+C"
        print(f"ended: {why}", flush=True)
        return 0
    finally:
        store.close()
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
