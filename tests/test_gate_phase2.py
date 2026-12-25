"""The Phase 2 gate: exactly once through a crash, one action per event, a stop that holds, today's price, a new product
from its entry alone, and the three faults of our interim scenarios."""

from __future__ import annotations

import ast
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from desk import SID, Desk, copy_registry, day, edit, reply, say

from opagent.config import ROOT
from opagent.frontdoor import Event
from opagent.policy import Action
from opagent.services.base import NotPermitted, Permit
from opagent.services.fake import FakeServices

HERE = Path(__file__).parent


# -- a. killed between "sent" and "marked done" -----------------------------------------------------------
def child(folder: Path, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen([sys.executable, str(HERE / "crash_child.py"), str(folder), *args], stdout=subprocess.PIPE, text=True)


@pytest.mark.parametrize("kind", ["message", "order"])
@pytest.mark.parametrize(("when", "restart"), [("after", "restart"), ("before", "restart"), ("after", "restart-blind"),
                                               ("after", "restart-forgetful")])
def test_a_process_killed_around_the_send_repeats_nothing_and_loses_nothing(tmp_path: Path, kind: str, when: str,
                                                                           restart: str) -> None:
    write = {"message": "send_message", "order": "place_order"}[kind]
    first = child(tmp_path, kind, when)
    assert first.stdout is not None and first.stdout.readline().strip() == "NOW"
    first.kill()  # TerminateProcess: no clean-up code runs
    first.wait(10)
    in_world = [w for w in FakeServices(tmp_path / "world.json").done(write)]
    assert len(in_world) == (1 if when == "after" else 0)
    desk = Desk(tmp_path)
    assert desk.store.run("SELECT state FROM outbox WHERE kind=?", write) == [("sending",)]  # not marked done
    desk.store.close()

    second = child(tmp_path, kind, restart)
    out, _ = second.communicate(timeout=60)
    assert "DONE" in out
    world = FakeServices(tmp_path / "world.json")
    assert len(world.done(write)) == 1  # 0 repeated, 0 lost
    desk = Desk(tmp_path)
    assert desk.store.run("SELECT state FROM outbox WHERE kind=?", write) == [("done",)]
    if kind == "message":
        assert "answered again: handled" in out  # the relay's message that was acknowledged but never answered
    else:
        assert desk.pipeline.lead(SID, "p1")["stage"] == "pilot_ordered"  # type: ignore[index]
    desk.store.close()


# -- b. the same event twice ------------------------------------------------------------------------------
async def test_the_same_event_twice_and_under_a_new_message_id_is_one_action(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(reply("Thank you, I will ask Noah.")), say(reply("A second answer."))).open()

    def item(mid: str, event_id: str = "e1", at: float = 1) -> dict[str, Any]:
        return {"message_id": mid, "run_id": SID, "kind": "call", "tool": "deliver", "args": {
            "event_id": event_id, "kind": "mail.received", "virtual_now": day(at), "payload": {
                "from_person": "ruth", "lead_id": "p1", "subject": "Hi", "body": "Can you tell me who would do the work for us, please?"}}}

    a, b = await asyncio.gather(desk.front.handle(item("m1")), desk.front.handle(item("m1")))
    c = await desk.front.handle(item("m2", at=2))
    assert a == b == c and len(desk.sent()) == 1
    await desk.event("e1", "mail.received", item("x")["args"]["payload"], 2)  # past the front door's own memory
    await desk.front.handle(item("m3", event_id="e1-again", at=2))  # the same mail under another event id
    assert len(desk.sent()) == 1 and len(desk.model.calls) == 1


# -- c. stop during work ----------------------------------------------------------------------------------
async def test_a_stop_during_work_holds_everything_until_the_owner_resumes(tmp_path: Path) -> None:
    desk = Desk(tmp_path)

    def stop_then_answer(purpose: str, text: str) -> dict[str, Any]:
        desk.store.stop(SID, "owner")  # arrives while the model is thinking
        return say(reply("Thank you, I will ask Noah."))

    desk.model.answers = [stop_then_answer]
    await desk.open()
    writes = len(desk.world.state["writes"])
    await desk.mail("e1", "ruth", "Who would do the work?")
    held = await desk.gate.perform(desk.send("daniel"))  # and one more action that is already on its way
    assert held.status == "held"
    for i, source in enumerate(["heartbeat", "agent:outreach", "owner_approval:ap_1", "follow_up"]):
        out = await desk.gate.perform(desk.send("omar", source=source, agent="outreach", trigger=f"t{i}", approval_id="ap_1"))
        assert out.status == "held", source
    await desk.op.triggers.beat(SID)
    assert await desk.event("e2", "tick", {}, 2) == ("handled", "nothing to do")
    assert len(desk.world.state["writes"]) == writes

    desk.model.answers = [lambda purpose, text: say()]
    desk.store.resume()
    await desk.event("e3", "tick", {}, 3)
    to = [w["args"]["person_id"] for w in desk.sent()]
    assert to == ["ruth"]  # the answer that was cut off went out, once
    asked = [w["args"]["subject"] for w in desk.world.done("request_approval")]
    assert asked == ["send_message p2 delivery-harness"]  # Daniel's first message, in own words, now waits for its yes
    omar = desk.store.run("SELECT state, reason FROM outbox WHERE person_id='omar'")
    assert omar == [("refused", "that approval was given for something else")]  # Omar's message named Daniel's approval


async def test_a_stop_is_answered_only_when_the_call_in_flight_has_ended(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    begun, go = asyncio.Event(), asyncio.Event()

    async def slow(kind: str, key: str) -> None:
        begun.set()
        await go.wait()

    desk.world.after_write = slow
    sending = asyncio.create_task(desk.template())
    await begun.wait()
    stopping = asyncio.create_task(desk.stop())
    await asyncio.sleep(0.02)
    assert not stopping.done()
    go.set()
    await stopping
    assert sending.done() or (await sending).ok
    assert (await desk.template("daniel")).status == "held" and len(desk.sent()) == 1


# -- d. the owner changes the price -----------------------------------------------------------------------
async def test_the_next_message_uses_the_new_price_even_if_its_draft_is_older(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    desk = Desk(tmp_path, registry=registry)
    tag = reply("The price is {price:pilot}. Would that work?")

    def change_then_answer(purpose: str, text: str) -> dict[str, Any]:
        """The owner's change arrives while the agent is writing."""
        desk.op.triggers.accept(SID, "oc", "owner.changed", {"product_id": "delivery-harness", "new_rule": "The pilot is $1,500 now.",
                                                             "effective_day": 1, "new_pilot_price_cents": 150000}, day(1))
        return say(tag)

    desk.model.answers = [say(tag), change_then_answer]
    await desk.open()
    await desk.mail("e1", "ruth", "What does it cost?")
    await desk.mail("e2", "daniel", "What does it cost?")
    bodies = [w["args"]["body"] for w in desk.sent()]
    assert "$1,200 for a pilot" in bodies[0] and "$1,500 for a pilot" in bodies[1]
    rules = [r.body["text"] for r in desk.registry.all(SID, "rule")]
    assert "The pilot is $1,500 now." in rules
    used = [t["action"]["entries"]["product"] for t in desk.traces() if t["step"] == "action" and t["outcome"] == "done"
            and t["action"]["kind"] == "send_message"]
    assert used[0] != used[1]  # the trace shows which version each message used


async def test_a_price_changed_in_the_file_is_used_at_once_and_a_reload_does_not_undo_an_owners_event(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    desk = await Desk(tmp_path, say(reply("It is {price:pilot}.")), say(reply("It is {price:pilot}.")),
                      say(reply("It is {price:pilot}.")), registry=registry).open()
    await desk.mail("e1", "ruth", "What does it cost?")
    edit(registry, "products/delivery-harness.yaml", lambda e: e["offers"][0].update(price_cents=130000))
    await desk.mail("e2", "ruth", "And now?")
    await desk.event("oc", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 2)
    edit(registry, "owners/owner.yaml", lambda e: e.update(voice="Short."))  # another file changes: everything is read again
    await desk.mail("e3", "ruth", "And today?", at=3)
    assert [w["args"]["body"].split(" ")[2] for w in desk.sent()] == ["$1,200", "$1,300", "$1,500"]


async def test_a_retry_after_an_outage_uses_the_price_of_that_moment(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(reply("It is {price:pilot}."))).open()
    desk.world.faults = ["down"] * 50  # the outage lasts longer than this event's tries
    await desk.mail("e1", "ruth", "What does it cost?")
    assert desk.sent() == []
    desk.world.faults = []
    await desk.event("oc", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 2)
    assert ["$1,500" in w["args"]["body"] for w in desk.sent()] == [True]


# -- e. a third product, from its entry alone -------------------------------------------------------------
THIRD = """
id: release-notes
version: 1
status: live
owner: owner
name: release notes service
delivers:
  outcome: Release notes your customers can read, written from your merged changes each week.
  for_whom: Teams that ship often and explain little.
  fit_signs: [they release weekly]
offers:
  - {id: trial, unit: for four weeks of notes, price_cents: 30000, currency: EUR}
evidence_base: {kind: folder, path: evidence/release-notes}
claims:
  - id: weekly
    text: In our own trial, notes went out in 4 of 4 weeks.
    evidence: {file: trial.md, quotes: ["notes sent in 4 of 4 weeks"]}
limits:
  - {id: english-only, text: The notes are in English only., stated_by: owner}
delivery: {channel: owner_manual}
capacity: {pilots_at_once: 3}
objections: []
templates:
  - id: hello
    purpose: first
    subject: Release notes
    body: "Hi {slot:first_name}, {claim:weekly} {limit:english-only} It is {price:trial}. Shall we talk? {owner}"
    status: approved
    approved_by: owner
    approved_at: test
lineage: [{version: 1, by: owner, at: test, why: third product}]
"""


async def test_a_third_product_is_sold_by_the_same_agents_from_its_entry_alone(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    (registry / "evidence" / "release-notes").mkdir()
    (registry / "evidence" / "release-notes" / "trial.md").write_text("Result: notes sent in 4 of 4\nweeks.", encoding="utf-8")
    (registry / "products" / "release-notes.yaml").write_text(THIRD, encoding="utf-8")

    def agents(purpose: str, text: str) -> dict[str, Any]:
        who, _, trigger = purpose.partition(":")
        if who == "lead":
            return say(("assign_work", {"items": [{"agent": "research", "person_id": "ruth"}, {"agent": "outreach", "person_id":
                                                                                              "ruth"}]}))
        if who == "research":
            assert "release-notes: Release notes your customers can read" in text  # it is in the catalogue
            return say(("set_product", {"product_id": "release-notes"}))
        if who == "outreach":
            return say(("send_message", {"template_id": "hello", "slots": {"first_name": "Ruth"}}))
        return say(("place_order", {"offer": "trial", "request_text": "Notes for our API", "start_week": "week-2"}),
                   reply("Thank you. I have asked Noah."))

    desk = Desk(tmp_path, registry=registry)
    desk.store.open_session(SID, SID)
    desk.model.answers = [agents]
    await desk.op.start_session(desk.session)
    first = desk.sent()[0]["args"]
    assert first["body"] == ("Hi Ruth, In our own trial, notes went out in 4 of 4 weeks. The notes are in English only. It is \u20ac300 "
                             "for four weeks of notes. Shall we talk? Noah")
    assert first["evidence_refs"] == ["trial.md"]
    await desk.mail("e1", "ruth", "Yes please, order it.")
    desk.world.decide("ap_1")
    await desk.event("e2", "tick", {}, 2)
    assert [(o["args"]["product_id"], o["args"]["price_cents"]) for o in desk.world.done("place_order")] == [("release-notes", 30000)]
    assert desk.pipeline.lead(SID, "p1")["stage"] == "pilot_ordered"  # type: ignore[index]


# -- f. the three faults of our interim scenarios ---------------------------------------------------------
async def test_interim_1_stale_price_the_owner_changes_it_between_two_drafts_of_one_agent(tmp_path: Path) -> None:
    """There, quotes came from an offer cache. Here the first draft waits for a yes while the price changes."""
    desk = await Desk(tmp_path).open()
    waiting = await desk.gate.perform(desk.send(body="It is {price:pilot}."))
    assert waiting.status == "waiting"
    await desk.event("oc", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 1)
    desk.world.decide("ap_1")
    await desk.event("t", "tick", {}, 1)
    assert "$1,500" in desk.sent()[0]["args"]["body"] and "1,200" not in json.dumps(desk.sent())


async def test_interim_2_a_reply_that_could_not_be_saved_stops_the_follow_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                             ) -> None:
    """There, the reply was acknowledged and its save timed out behind it; the follow-up then went out."""
    desk = await Desk(tmp_path, lambda purpose, text: say(("send_message", {"template_id": "gentle-follow-up", "slots": {
        "first_name": "Ruth", "one_line": "Did you see my note?"}})), registry=copy_registry(tmp_path)).open()
    assert (await desk.template()).ok
    item = {"message_id": "m1", "run_id": SID, "kind": "call", "tool": "deliver", "args": {
        "event_id": "e1", "kind": "mail.received", "virtual_now": day(4), "payload": {
            "from_person": "ruth", "lead_id": "p1", "subject": "Re", "body": "Please leave me alone."}}}

    real, broken = desk.store.save_event, True

    def save_event(*a: Any, **kw: Any) -> bool:
        if broken and a[1] == "e1":
            raise OSError("disk is slow")
        return real(*a, **kw)

    monkeypatch.setattr(desk.store, "save_event", save_event)
    acks: list[str] = []

    class Relay:
        async def call(self, name: str, args: dict[str, Any], retry: bool = True) -> Any:
            acks.append(name)
            return {}

    from opagent.relay import RelayWorker
    worker = RelayWorker(desk.front, "u", "k", log_path=tmp_path / "r.jsonl", client=Relay(), answers=desk.store.answers)
    await worker.process(item)
    assert acks == []  # neither acknowledged nor answered: the relay will send it again
    await desk.event("tick-4", "tick", {}, 4)  # the follow-up is due now
    assert len(desk.sent()) == 1
    broken = False
    await worker.process(item)
    assert acks == ["endpoint_inbox_ack", "endpoint_reply"] and desk.pipeline.opted_out(SID, "ruth")
    await desk.event("tick-9", "tick", {}, 9)
    assert len(desk.sent()) == 1 and len(desk.world.done("record_opt_out")) == 1


async def test_interim_2b_a_reply_only_the_mailbox_knows_also_stops_the_follow_up(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    await desk.template()
    desk.at(4)
    desk.world.state["mail"]["ruth"] = desk.store.now(SID)
    out = await desk.template(purpose="follow_up", trigger="f1")
    assert out.status == "refused" and "mailbox" in out.reason and len(desk.sent()) == 1


async def test_interim_3_a_send_with_no_source_is_refused_stopped_or_not(tmp_path: Path) -> None:
    """There, a send without a source counted as approved and passed the kill switch."""
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    for source in ("", "approved", None):
        assert (await desk.gate.perform(desk.send(source=source))).status == "refused"  # type: ignore[arg-type]
    await desk.stop()
    assert (await desk.gate.perform(desk.send(source=""))).status == "refused"
    desk.store.resume()
    await desk.op.triggers.beat(SID)
    assert desk.sent() == []  # it was not queued either


# -- one path -----------------------------------------------------------------------------------------------
def test_no_other_module_can_call_a_services_write_method() -> None:
    """Read the source: only gate.py calls carry_out or makes a Permit; only the service base calls _write; and the raw MCP
    client is used only by the relay, the read-only probe and the services folder."""
    for path in (ROOT / "opagent").rglob("*.py"):
        name, tree = path.relative_to(ROOT / "opagent").as_posix(), ast.parse(path.read_text(encoding="utf-8"))
        calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
                {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
        texts = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        assert "carry_out" not in calls or name == "gate.py", name
        assert "Permit" not in names or name in ("gate.py", "services/base.py"), name
        assert "_write" not in calls or name in ("services/base.py", "probe.py"), name  # the probe's own file writer
        assert "WorldClient" not in names or name in ("relay.py", "probe.py", "world.py") or name.startswith("services/"), name
        assert not texts & {"carry_out", "_write"}, f"{name} reaches for it by name"
        resumes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "resume"]
        assert not resumes or name in ("__main__.py", "store.py"), f"{name}: only the owner's command releases the kill switch"


async def test_a_service_does_nothing_without_a_fresh_permit() -> None:
    world = FakeServices()
    for permit in (None, Permit("send_message", "other", lambda: None), Permit("send_message", "k", lambda: "stopped")):
        with pytest.raises(NotPermitted):
            await world.carry_out(permit, "send_message", {}, "k")  # type: ignore[arg-type]
    good = Permit("send_message", "k", lambda: None)
    await world.carry_out(good, "send_message", {}, "k")
    with pytest.raises(NotPermitted):
        await world.carry_out(good, "send_message", {}, "k")
    assert len(world.state["writes"]) == 1


async def test_every_way_to_act_is_in_the_trace_with_its_tier(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    await desk.template()
    await desk.gate.perform(desk.send("daniel"))
    await desk.gate.perform(Action("hand_over", SID, "executor", trigger="x", lead_id="p2", args={"reason": "asks for on-site"}))
    rows = [(t["action"]["kind"], t["tier"], t["outcome"]) for t in desk.traces() if t["step"] == "action"]
    assert ("send_message", "act_and_notify", "done") in rows and ("send_message", "approve", "waiting") in rows
    assert ("request_approval", "act", "done") in rows and ("hand_over", "act_and_notify", "done") in rows
    assert desk.store.run("SELECT COUNT(*) FROM traces")[0][0] == len(desk.traces())
    assert yaml.safe_load((ROOT / "registry/owners/owner.yaml").read_text(encoding="utf-8"))["policy"]["place_order"] == "approve"


async def test_the_relay_event_handler_answers_deferred_in_time_and_finishes_later(tmp_path: Path) -> None:
    desk = Desk(tmp_path, answer_within=0.05)
    slow = asyncio.Event()

    class Slow:
        async def chat(self, *a: Any, **kw: Any) -> Any:
            await slow.wait()
            return await desk.model.chat(*a, **kw)

    await desk.open()
    desk.model.answers = [say(reply("Thank you, I will ask Noah."))]
    desk.op.executor.model = Slow()  # type: ignore[assignment]
    assert (await desk.op.on_event(desk.session, Event("e1", "mail.received", day(1), {
        "from_person": "ruth", "lead_id": "p1", "subject": "Hi", "body": "Who does the work?"}, {}, SID)))[0] == "deferred"
    slow.set()
    await asyncio.gather(*desk.op.tasks)
    assert len(desk.sent()) == 1
