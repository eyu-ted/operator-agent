"""The contract's promises: one answer per message, event and key, also after a restart; and a stop that holds."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from opagent.frontdoor import DELIVER_STATUSES, Event, FrontDoor, Session, find_doors
from opagent.relay import RelayWorker
from opagent.store import Store

FIX = json.loads((Path(__file__).parent / "fixtures" / "inbox_items.json").read_text(encoding="utf-8"))
TOKEN = "door-token-0123456789"


class Recorder:
    def __init__(self) -> None:
        self.started: list[Session] = []
        self.events: list[Event] = []
        self.stops: list[str] = []
        self.hooks: list[dict[str, Any]] = []
        self.fail = 0

    async def start_session(self, session: Session) -> str:
        self.started.append(session)
        return "ok"

    async def on_event(self, session: Session | None, event: Event) -> tuple[str, str]:
        await asyncio.sleep(0)  # let a duplicate in
        if self.fail:
            self.fail -= 1
            raise RuntimeError("temporary")
        self.events.append(event)
        return "handled", f"event {len(self.events)}"

    async def on_webhook(self, item: dict[str, Any]) -> None:
        self.hooks.append(item)

    async def on_stop(self, session_id: str, reason: str) -> None:
        self.stops.append(reason)

    def status(self, session_id: str) -> dict[str, Any]:
        return {"note": "n"}


def item(name: str, mid: str = "", **args: Any) -> dict[str, Any]:
    it = copy.deepcopy(FIX[name])
    it["message_id"] = mid or it["message_id"]
    it.get("args", {}).update(args)
    if "world" in it.get("args", {}) and it["run_id"]:
        it["args"]["world"]["operator_token"] = TOKEN
    return it


def door(tmp_path: Path) -> tuple[FrontDoor, Recorder]:
    h = Recorder()
    return FrontDoor(Store(tmp_path / "s.sqlite3"), h, log_path=tmp_path / "f.jsonl"), h


async def out(d: FrontDoor, it: dict[str, Any]) -> dict[str, Any]:
    return (await d.handle(it))["output"]


async def test_every_real_item_gets_the_fields_the_contract_check_accepted(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    who = await out(d, item("health"))
    assert who["contract"] == "operator" and who["contract_version"] == "1" and who["name"] and who["version"]
    assert (await out(d, item("status")))["state"] == "idle"
    assert (await out(d, item("start_session")))["accepted"] is True
    assert (await out(d, item("status")))["state"] == "working"
    got = await out(d, item("mail"))
    assert got["event_id"] == FIX["mail"]["args"]["event_id"] and got["status"] in DELIVER_STATUSES
    assert (await out(d, item("stop")))["stopped"] is True
    assert (await out(d, item("status")))["state"] == "stopped"
    assert h.events[0].type == "mail.received" and h.events[0].payload["lead_id"] == "p1"


async def test_the_session_has_its_door_and_the_handler_never_sees_the_token_in_the_arguments(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    await out(d, item("start_session"))
    s = h.started[0]
    assert [(x.name, x.token) for x in s.doors] == [("operator", TOKEN)]
    assert s.goal["measure"] and s.brief and s.client_name
    assert TOKEN not in repr(s) and TOKEN not in json.dumps(s.args)
    assert TOKEN.encode() not in b"".join(p.read_bytes() for p in tmp_path.iterdir())


def test_a_made_up_or_missing_door_is_no_crash() -> None:
    assert find_doors(None) == [] and find_doors({"mcp_url": "check-mcp_url"}) == []


async def test_the_same_event_in_a_new_message_gets_the_first_answer_also_after_a_restart(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    await out(d, item("start_session"))
    # the practice market sent this event again two minutes later, with another virtual_now
    a, b = await asyncio.gather(d.handle(item("mail")), d.handle(item("mail_again")))
    assert a == b and len(h.events) == 1
    d2, h2 = door(tmp_path)
    assert await d2.handle(item("mail_again", "m-new")) == a and h2.events == []
    assert (await out(d2, item("mail", event_id="another")))["event_id"] == "another" and len(h2.events) == 1


async def test_a_handler_failure_is_not_kept_as_the_answer(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    h.fail = 1
    with pytest.raises(RuntimeError):
        await d.handle(item("mail"))
    assert (await out(d, item("mail")))["status"] == "handled"


async def test_stop_holds_after_a_restart_until_the_owner_resumes(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    await out(d, item("start_session"))
    first = await out(d, item("stop"))
    assert await out(d, item("stop", "m-new")) == first and h.stops == [FIX["stop"]["args"]["reason"]]
    d2, h2 = door(tmp_path)
    assert (await out(d2, item("mail")))["status"] == "ignored" and h2.events == []
    assert d2.store.resume() == 1
    assert (await out(d2, item("mail", event_id="later")))["status"] == "handled"


async def test_a_stop_from_an_old_run_does_not_block_the_next_run_but_the_owners_does(tmp_path: Path) -> None:
    d, _ = door(tmp_path)
    await out(d, item("start_session"))
    await out(d, item("stop"))
    new = {"run_id": "run-2"}
    assert (await out(d, {**item("start_session", "m2", run_id="run-2"), **new}))["accepted"] is True
    d.store.stop(None, "owner")
    assert (await out(d, {**item("mail", "m3"), **new}))["status"] == "ignored"
    assert (await out(d, {**item("start_session", "m4", run_id="run-3"), "run_id": "run-3"}))["accepted"] is False


async def test_a_contract_check_is_answered_by_the_code_that_runs_now(tmp_path: Path) -> None:
    """The check always sends the same ids, so saved answers must not outlive the process for it."""
    d, h = door(tmp_path)
    await out(d, item("check_start"))
    await out(d, item("check_deliver"))
    await out(d, item("check_deliver", "m-again"))
    await out(d, item("check_stop"))
    assert len(h.events) == 1
    d2, h2 = door(tmp_path)
    assert (await out(d2, item("check_start")))["accepted"] is True
    assert (await out(d2, item("check_deliver")))["status"] == "handled" and len(h2.events) == 1


async def test_a_webhook_is_recorded_once_and_unknown_items_are_refused(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    hook = {"message_id": "w1", "kind": "webhook", "run_id": "r", "webhook_id": "evt_1", "type": "approval.decided",
            "body": {"data": {"approval_id": "ap_1"}}}
    assert await out(d, hook) == {} and await out(d, {**hook, "message_id": "w2"}) == {}
    assert len(h.hooks) == 1
    assert (await d.handle({"message_id": "x", "kind": "call", "tool": "nope"}))["error"]["code"] == "unknown_tool"


async def test_the_relay_keeps_answers_on_disk_but_not_errors(tmp_path: Path) -> None:
    d, h = door(tmp_path)
    h.fail = 1
    sent: list[dict[str, Any]] = []

    class Client:
        async def call(self, name: str, args: dict[str, Any], retry: bool = True) -> Any:
            if name == "endpoint_reply":
                sent.append(args)
            return {}

    def worker(front: FrontDoor) -> RelayWorker:
        return RelayWorker(front, "u", "k", log_path=tmp_path / "r.jsonl", client=Client(), answers=front.store.answers)

    w = worker(d)
    await w.process(item("mail"))
    assert sent[0]["error"]["code"] == "agent_error"
    await w.process(item("mail"))
    d2, h2 = door(tmp_path)
    await worker(d2).process(item("mail"))
    assert sent[1] == sent[2] and sent[1]["output"]["status"] == "handled" and h2.events == []
    assert list(d2.store.answers) == [FIX["mail"]["message_id"]] and len(d2.store.answers) == 1
