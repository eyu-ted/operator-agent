"""A real process for the crash tests. It prints a line at the moment it is to be killed, and then waits for that.

    python crash_child.py <folder> message|order before|after|restart|restart-blind|restart-forgetful

before: killed when the action is noted but the service was not called yet. after: killed when the service has done it but
our record does not say so. restart: a new process picks up what is left, and prints DONE. blind: the service cannot be
asked whether a key was used. forgetful: it can be asked, but would do the same key twice.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
from desk import SID, Desk, day, reply, say  # noqa: E402

from opagent.services.base import Receipt  # noqa: E402
from opagent.services.fake import FakeServices  # noqa: E402

WATCHED = {"message": "send_message", "order": "place_order"}


def wait_to_be_killed(line: str) -> None:
    print(line, flush=True)
    time.sleep(120)


class World(FakeServices):
    watch, when = "", ""

    async def _write(self, kind: str, args: dict[str, Any], key: str) -> Receipt:
        if kind == self.watch and self.when == "before":
            wait_to_be_killed("NOW")
        receipt = await super()._write(kind, args, key)
        if kind == self.watch and self.when == "after":
            wait_to_be_killed("NOW")
        return receipt


def item() -> dict[str, Any]:
    return {"message_id": "m1", "run_id": SID, "kind": "call", "tool": "deliver",
            "args": {"event_id": "mail-1", "kind": "mail.received", "virtual_now": day(1),
                     "payload": {"from_person": "ruth", "lead_id": "p1", "subject": "Yes", "body": "We would like the pilot."}}}


async def main(folder: Path, kind: str, when: str) -> None:
    world = World(folder / "world.json", can_look_up=not when.endswith("blind"), repeats_keys=when.endswith("forgetful"))
    world.watch, world.when = WATCHED[kind], when
    answer = say(reply("Thank you. I will ask Noah for a start date.")) if kind == "message" else \
        say(("place_order", {"offer": "pilot", "request_text": "Five small fixes", "start_week": "week-2"}))
    desk = Desk(folder, lambda purpose, text: answer, world=world)
    if when.startswith("restart"):
        await desk.op.go_back_in(desk.session)
        for old in desk.store.unanswered():
            print("answered again:", (await desk.front.handle(old))["output"]["status"], flush=True)
        while desk.op.tasks:
            await asyncio.sleep(0.01)
        print("DONE", flush=True)
        return
    await desk.open()
    desk.front.before_ack(item())
    await desk.front.handle(item())
    if kind == "order":  # it waits for the owner; the owner says yes
        world.decide("ap_1")
        await desk.op.triggers.decided(SID, "ap_1")
    print("NOT KILLED", flush=True)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
