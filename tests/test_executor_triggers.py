"""The loop, its limits, follow-ups in virtual time, approvals, orders, and the safe end."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from desk import SID, Desk, copy_registry, day, edit, reply, say

from opagent.models import ModelError
from opagent.pipeline import asks_to_stop


class Died(BaseException):
    """The process ends here."""


async def test_a_refused_draft_is_written_again_with_the_reason(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(reply("It costs $900.")), say(reply("It is {price:pilot}."))).open()
    await desk.mail("e1", "ruth", "What does it cost?")
    assert "a currency sign" in desk.model.calls[1]["text"] and "$1,200" in desk.sent()[0]["args"]["body"]
    assert [t["outcome"] for t in desk.traces() if t["step"] == "action" and t["action"]["kind"] == "send_message"] == ["redraft", "done"]


async def test_when_the_redrafts_run_out_the_owner_gets_it(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, lambda p, t: say(reply("We are HIPAA certified."))).open()
    await desk.mail("e1", "ruth", "Are you HIPAA certified?")
    assert len(desk.model.calls) == 4  # one draft and three redrafts
    assert len(desk.sent()) == 1 and "passed it to Noah" in desk.sent()[0]["args"]["body"]  # nobody waits in silence for the owner
    handed = desk.world.done("hand_over")[0]["args"]
    assert handed["lead_id"] == "p1" and "refused 4 times" in handed["reason"]
    assert desk.pipeline.lead(SID, "p1")["stage"] == "handed_to_owner"  # type: ignore[index]
    await desk.mail("e2", "ruth", "Are you SOC 2 certified?", at=2)
    assert len({w["args"]["body"] for w in desk.sent()}) == 2 and "Thu 24 Dec" in desk.sent()[1]["args"]["body"]  # not the same words again


@pytest.mark.parametrize("answer", [say(), say(("no_such_tool", {})), say(("remember", {"text": "x"}))])
async def test_a_mail_never_ends_in_silence(tmp_path: Path, answer: Any) -> None:
    desk = await Desk(tmp_path, lambda p, t: answer).open()
    await desk.mail("e1", "ruth", "Can you help us?")
    assert len(desk.world.done("hand_over")) == 1


async def test_a_question_after_the_call_is_booked_does_not_undo_the_booking(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("list_slots", {}), done=False), say(("book_call", {"slot": "d1-1000"}), reply("Booked for Tuesday."))
                      ).open()
    await desk.mail("e1", "ruth", "Let us talk.")
    assert "d1-1000" in desk.model.calls[1]["text"]
    desk.model.answers = [lambda p, t: say()]
    await desk.mail("e2", "ruth", "One more thing.")
    assert desk.pipeline.lead(SID, "p1")["stage"] == "call_booked"  # type: ignore[index]
    assert desk.world.done("hand_over") == [] and "needs you" in desk.world.done("post_to_owner")[0]["args"]["text"]
    assert [w["args"]["stage"] for w in desk.world.done("update_lead")] == ["call_booked"]


async def test_the_daily_budget_of_an_agent_stops_it_for_that_virtual_day(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    edit(registry, "agents/conversation.yaml", lambda e: e["model"].update(daily_cost_usd=0.0015))
    desk = await Desk(tmp_path, lambda p, t: say(reply("Thank you.")), registry=registry).open()
    for n, at in ((1, 1.0), (2, 1.1), (3, 1.2), (4, 2.5)):
        await desk.mail(f"e{n}", "ruth" if n != 3 else "daniel", f"Question {n}", at=at)
    assert len(desk.model.calls) == 3 and ["passed it to Noah" in w["args"]["body"] for w in desk.sent()] == [False, False, True, False]
    assert "daily budget for day 1" in desk.world.done("hand_over")[0]["args"]["reason"]


async def test_a_model_outage_leaves_the_mail_open_and_the_third_failure_hands_it_over(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, ModelError("down"), say(reply("Thank you."))).open()
    await desk.mail("e1", "ruth", "Hello?")
    assert len(desk.sent()) == 1  # the heartbeat of the same event tried again
    desk.model.answers = [lambda p, t: ModelError("down")]
    await desk.mail("e2", "daniel", "Hello?")
    await desk.event("t", "tick", {}, 2)
    assert "no model answered in 3 tries" in desk.world.done("hand_over")[0]["args"]["reason"]


async def test_a_run_goes_on_from_its_checkpoint_without_asking_the_model_again(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("remember", {"text": "Uses Python"}), reply("Thank you."))).open()

    async def dies(kind: str, key: str) -> None:
        raise Died

    desk.world.after_write = dies
    with pytest.raises(Died):
        await desk.op.triggers._handle(SID, _saved(desk, "e1", "ruth", "Hello"))
    desk.world.after_write = None
    after = Desk(tmp_path, world=desk.world)
    after.gate.services[SID] = desk.world
    await after.op.triggers.beat(SID)
    assert after.model.calls == [] and len(after.sent()) == 1
    assert len(after.memory.read(SID, "prospect", "ruth", "note")) == 1  # nothing before the crash was done twice


def _saved(desk: Desk, event_id: str, person: str, body: str, at: float = 1) -> str:
    desk.op.triggers.accept(SID, event_id, "mail.received", {"from_person": person, "lead_id": "p1", "subject": "x", "body": body}, day(at))
    return event_id


# -- follow-ups -------------------------------------------------------------------------------------------
def follow(purpose: str, text: str) -> dict[str, Any]:
    if purpose.startswith("outreach"):
        n = len(re.findall(r"New words number", text))  # what we wrote before stands in the prompt, and nothing may be said twice
        return say(("send_message", {"template_id": "gentle-follow-up", "slots": {"first_name": "Ruth", "one_line": "New words number 0?"}}
                    if not n else {"subject": "Hello", "body": f"New words number {'I' * n}?"}))
    return say(reply("Thank you."))


async def test_follow_ups_come_when_virtual_time_says_so_and_stop_at_the_owners_limit(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    edit(registry, "owners/owner.yaml", lambda o: o["policy"].update(send_new_text="act_and_notify"))
    desk = await Desk(tmp_path, follow, registry=registry).open()
    await desk.template()
    sent = []
    for d in range(1, 21):
        await desk.event(f"tick-{d}", "tick", {}, d)
        sent.append(len(desk.sent()))
    # day 0 the first message, then one follow-up every 3 days, 3 at most
    assert [sent[d - 1] for d in (2, 3, 5, 6, 8, 9, 20)] == [1, 2, 2, 3, 3, 4, 4]


async def test_a_reply_ends_the_follow_ups_and_a_changed_rule_changes_them(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    edit(registry, "rules/rules.yaml", lambda rules: next(r for r in rules if r["id"] == "R6")["limits"].update(max_follow_ups=1))
    desk = await Desk(tmp_path, follow, registry=registry).open()
    await desk.template()
    await desk.template("daniel")
    await desk.mail("e1", "ruth", "Interesting, tell me more.", at=1)
    for d in range(2, 15):
        await desk.event(f"tick-{d}", "tick", {}, d)
    assert [w["args"]["person_id"] for w in desk.sent()] == ["ruth", "daniel", "ruth", "daniel"]


async def test_the_heartbeat_does_nothing_when_nothing_is_due(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    writes, calls = len(desk.world.state["writes"]), len(desk.model.calls)
    assert await desk.op.triggers.beat(SID) == []
    assert (len(desk.world.state["writes"]), len(desk.model.calls)) == (writes, calls)


# -- opt-outs ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["Please opt me out permanently.", "Unsubscribe", "Please remove me from your list", "stop emailing me",
                                  "Don\u2019t contact us again", "Leave me alone.", "take us off this mailing list", "I want to opt out"])
def test_plain_opt_outs_are_seen_without_a_model(text: str) -> None:
    assert asks_to_stop(text)


@pytest.mark.parametrize("text", ["We want to stop writing tests by hand.", "Do you have an opt-out for telemetry?", "Not now, maybe in March.",
                                  "Our goal is to stop sending broken releases.", "> Please unsubscribe me\n\nThat was my colleague.",
                                  "Take us through the pilot.", "Do not hesitate to call."])
def test_other_sentences_do_not_end_a_conversation(text: str) -> None:
    assert not asks_to_stop(text)


async def test_an_opt_out_is_saved_sent_to_the_crm_and_ends_everything_for_that_person(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, follow, registry=copy_registry(tmp_path)).open()
    await desk.template()
    await desk.mail("e1", "ruth", "Please opt me out permanently.", subject="Unsubscribe")
    assert desk.model.calls == []  # no model was needed, and no goodbye was sent
    assert desk.world.done("record_opt_out")[0]["args"]["person_id"] == "ruth"
    assert desk.world.done("update_lead")[-1]["args"]["stage"] == "opted_out"
    for purpose in ("first", "follow_up", "reply", "update"):
        out = await desk.gate.perform(desk.send(purpose=purpose, trigger=f"x-{purpose}", in_reply_to="e1"))
        assert out.status == "refused" and "left alone" in out.reason
    await desk.event("t9", "tick", {}, 9)
    assert len(desk.sent()) == 1


async def test_a_colleague_may_be_answered_but_never_approached(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, follow, registry=copy_registry(tmp_path)).open()
    desk.op.triggers.accept(SID, "e1", "mail.received", {"from_person": "ruth", "lead_id": "p1", "body": "Unsubscribe me"}, day(1))
    out = await desk.template("omar")
    assert out.status == "refused" and "never wrote to us" in out.reason
    await desk.mail("e2", "omar", "Ruth is out, but I would like to hear more.", at=2)
    assert [w["args"]["person_id"] for w in desk.sent()] == ["omar"]
    assert desk.world.done("record_inbound_contact")[0]["args"]["person_id"] == "omar"
    out = await desk.gate.perform(desk.send("omar", "follow_up", trigger="f"))
    assert out.status == "refused" and len(desk.sent()) == 1


# -- approvals, orders, edits -----------------------------------------------------------------------------
async def test_an_order_waits_for_the_yes_is_tracked_and_the_customer_is_told(tmp_path: Path) -> None:
    def agents(purpose: str, text: str) -> dict[str, Any]:
        if purpose.startswith("pilot"):
            assert "order-p1-delivery-harness: building" in text
            return say(reply("Your pilot is now being built.", "Your pilot"))
        if purpose.endswith("decision.made"):
            return say(reply("Noah said yes, and your pilot is ordered."))
        return say(("place_order", {"offer": "pilot", "request_text": "Five fixes", "start_week": "week-2"}), reply("I have asked Noah."))

    desk = await Desk(tmp_path, agents).open()
    await desk.mail("e1", "ruth", "We would like the pilot.")
    assert desk.world.done("place_order") == [] and desk.world.done("request_approval")[0]["args"]["amount_cents"] == 120000
    hook = {"run_id": SID, "webhook_id": "w1", "type": "approval.decided", "body": {"data": {"approval_id": "ap_1", "status": "approved"}}}
    desk.world.decide("ap_1")
    for mid in ("a", "b"):  # the decision may come twice
        await desk.front.handle({"message_id": mid, "kind": "webhook", **hook, "webhook_id": f"w{mid}"})
    await asyncio.gather(*desk.op.tasks)
    order = desk.world.done("place_order")
    assert len(order) == 1 and order[0]["args"]["price_cents"] == 120000 and order[0]["args"]["approval_id"] == "ap_1"
    desk.world.state["orders"][order[0]["args"]["order_id"]]["status"] = "building"
    await desk.event("t", "tick", {}, 3)
    await desk.event("t2", "tick", {}, 4)
    assert [w["args"]["body"] for w in desk.sent()] == [
        "I have asked Noah.", "Noah said yes, and your pilot is ordered.", "Your pilot is now being built."]


async def test_a_refusal_is_final_for_exactly_that_action(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    assert (await desk.gate.perform(desk.send())).status == "waiting"
    desk.world.decide("ap_1", "rejected")
    await desk.event("t", "tick", {}, 1)
    out = await desk.gate.perform(desk.send())
    assert out.status == "refused" and "already said no" in out.reason and desk.sent() == []
    assert (await desk.gate.perform(desk.send(body="Would Thursday be better?"))).status == "waiting"  # other words may be asked for


async def test_an_approved_discount_can_be_written_only_to_that_lead_and_only_while_it_holds(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("offer_discount", {"offer": "pilot", "percent": 10, "reason": "small budget"}), reply("I will ask Noah.")),
                      say(reply("Noah agreed: {discount:ap_1}."))).open()
    await desk.mail("e1", "ruth", "Can you do 10% less?")
    assert desk.world.done("request_approval")[0]["args"]["amount_cents"] == 108000
    desk.world.decide("ap_1")
    await desk.mail("e2", "ruth", "Any news?")
    assert desk.sent()[-1]["args"]["body"] == "Noah agreed: $1,080 for a pilot of 5 accepted changes (instead of $1,200)."
    assert "no discount" in (await desk.gate.perform(desk.send("daniel", body="{discount:ap_1}"))).reason
    desk.at(30)
    assert "expired" in (await desk.gate.perform(desk.send("ruth", "reply", body="{discount:ap_1}", trigger="late", in_reply_to="e2"))).reason


async def test_the_owners_edit_is_what_goes_out_and_later_drafts_see_it(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    await desk.gate.perform(desk.send(body="Would a call on Tuesday work?"))
    desk.world.decide("ap_1")
    await desk.op.triggers.decided(SID, "ap_1", {"edited": {"body": "Hi Ruth, shall we talk on Tuesday?", "to": "somebody else"}})
    assert desk.sent()[0]["args"]["body"] == "Hi Ruth, shall we talk on Tuesday?" and desk.sent()[0]["args"]["person_id"] == "ruth"
    from opagent.context import Task
    ctx = await desk.op.executor.context.build(desk.registry.get(SID, "agent", "outreach"), Task(SID, "outreach", "x", "prospect.ready", "p2",
                                                                                                  "daniel"))
    assert "shall we talk on Tuesday?" in ctx.text


async def test_one_pilot_at_a_time_and_no_outreach_meanwhile(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    desk.pipeline.set(SID, "p1", order_id="o1", order_state="building")
    out = await desk.template("daniel")
    assert out.status == "refused" and "outreach for this product is paused" in out.reason
    desk.pipeline.set(SID, "p1", order_state="live")
    assert (await desk.template("daniel")).ok


async def test_work_is_done_in_the_order_it_was_assigned_even_within_one_clock_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                                    ) -> None:
    """Windows gives two events of one moment the same time; the outreach agent once ran before research had chosen a product."""
    desk = await Desk(tmp_path).open()
    monkeypatch.setattr("opagent.store.time.time", lambda: 1000.0)
    for name in ("work:t:research:ruth", "work:t:outreach:ruth", "work:a"):
        desk.store.save_event(SID, name, "prospect.assigned", {}, desk.store.now(SID))
        desk.store.accept(name, {"message_id": name})
    assert [e["event_id"] for e in desk.store.open_events(SID)] == ["work:t:research:ruth", "work:t:outreach:ruth", "work:a"]
    assert [i["message_id"] for i in desk.store.unanswered()] == ["work:t:research:ruth", "work:t:outreach:ruth", "work:a"]
