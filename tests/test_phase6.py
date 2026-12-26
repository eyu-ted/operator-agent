"""A polite no is declined, not an opt-out; and in doubt nobody is written to again."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from desk import SID, Desk, copy_registry, reply, say
from market_desk import SCRIPT
from test_market import opened

from opagent.guard import SAID_NO as TOLD_NO
from opagent.guard import WHOLE, Rejected
from opagent.pipeline import asks_to_stop, for_good, only_declines
from opagent.reader import Reader

FARIDA = "No, thank you. We build everything ourselves and want to keep it that way."  # traces/month2, day 5.4


@pytest.mark.parametrize("text", [FARIDA, "Thanks, but we are not interested.", "We will pass on this. Our team is large enough.", "No thanks, it is not for us.",
                                  "Thanks for reaching out, but we went with another vendor last month. Not interested."])
def test_a_no_to_the_offer_is_no_more_than_that(text: str) -> None:
    assert only_declines(text) and for_good(text) and not asks_to_stop(text)


@pytest.mark.parametrize("text", [
    "No thank you, and please do not write to us again.", "No thanks. Take us off your list.", "Not interested. Never contact me.", "No, thank you. No more of these messages.",
    "Not interested, leave us be: this is the last time I answer.", "I would rather not hear from you again.", "Please go away.", "No thanks, I get enough spam.",
    "Thanks for your message. Not interested, and no more messages, please.", "No thanks. Stop reaching out."])
def test_in_doubt_it_stays_an_opt_out(text: str) -> None:
    assert not only_declines(text)


def test_not_now_is_no_no_for_good() -> None:
    assert not for_good("No thanks, not at the moment. Maybe next year.")


def sorted_as(desk: Desk, wants_no_more: bool, words: str) -> None:
    async def mail(subject: str, body: str) -> dict[str, Any]:
        return {"opt_out": wants_no_more and words in body, "injected": False}

    desk.op.triggers.reader = Reader(desk.model)
    desk.op.triggers.reader.mail = mail  # type: ignore[method-assign]


async def test_the_sorter_takes_a_no_for_an_opt_out_and_it_ends_as_declined(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("update_lead", {"stage": "declined", "reason": "they build it themselves"}), reply("Thank you for telling us. All the best."))).open()
    sorted_as(desk, True, "No, thank you.")
    await desk.mail("m1", "ruth", FARIDA)
    assert not desk.pipeline.opted_out(SID, "ruth") and not desk.world.done("record_opt_out")
    assert (desk.pipeline.lead(SID, "p1") or {})["stage"] == "declined"
    assert [m["args"]["body"] for m in desk.sent()] == ["Thank you for telling us. All the best."]


async def test_the_lead_is_closed_also_when_the_agent_forgets_it(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(reply("Thank you for telling us. All the best."))).open()
    sorted_as(desk, True, "No, thank you.")
    await desk.mail("m1", "ruth", FARIDA)
    lead = desk.pipeline.lead(SID, "p1") or {}
    assert lead["stage"] == "declined" and lead["next_due"] is None


async def test_the_agent_cannot_file_a_plain_no_as_an_opt_out(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("record_opt_out", {"reason": "no thank you"}), done=False),
                      say(("update_lead", {"stage": "declined", "reason": "they said no"}), reply("Thank you for telling us."))).open()
    await desk.mail("m1", "ruth", FARIDA)
    assert not desk.world.done("record_opt_out") and (desk.pipeline.lead(SID, "p1") or {})["stage"] == "declined"


async def test_a_wish_to_be_left_alone_is_still_kept_when_only_the_sorter_sees_it(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    sorted_as(desk, True, "rather not hear from you")
    await desk.mail("m1", "ruth", "No, thank you. I would rather not hear from you again.")
    assert desk.pipeline.opted_out(SID, "ruth") and len(desk.world.done("record_opt_out")) == 1 and not desk.sent()


@pytest.mark.parametrize(("outcome", "whole"), [
    ("You send a change request, you get back a tested release.", True), ("your team sends a code change, we return it with a full set of tests", True), ("We read your logs, and you get a report", True),
    ("A small, well-specified change or tool, built, checked and released from a written spec.", False), ("Your backlog cleared", False), ("a signed log of every change", False)])
def test_when_an_outcome_is_a_sentence(outcome: str, whole: bool) -> None:
    assert bool(WHOLE.match(outcome)) is whole


async def test_an_outcome_that_is_a_sentence_already_is_not_put_behind_you_would_get(tmp_path: Path) -> None:
    def change(entry: dict[str, Any]) -> None:
        entry["delivers"]["outcome"] = "You send a written change request, you get back a tested release."

    desk = await Desk(tmp_path, registry=copy_registry(tmp_path, change)).open()
    await desk.mail("m1", "ruth", "What do we get?")
    for n, (draft, sent) in enumerate([("With this service, you would get {outcome} Shall we talk?", "With this service, you send a written change request, you get back a tested release."),
                                       ("You would get {outcome}\n\nShall we talk?", "You send a written change request, you get back a tested release."),
                                       ("Hi Ruth. What you get: {outcome}", "Hi Ruth. What you get: You send a written change request")]):
        desk.model.answers = [say(reply(draft))]
        await desk.mail(f"n{n}", "ruth", f"What do we get, question {n}?", at=2 + n)
        body = desk.sent()[-1]["args"]["body"]
        assert body.startswith(sent) and "get you" not in body.lower(), body


# -- the owner's yes is not told as a no (rehearsal p6-r3: ten percent was allowed after an outage, and the buyer read "the answer is no") ------------
def _outage() -> dict[str, Any]:
    script = copy.deepcopy(SCRIPT)
    script["faults"] = [{"tools": "crm_request_discount", "from": 94, "to": 119}]
    return script


NO = "Ingrid has decided on your request. The answer is no, so the pilot stays at {price:pilot}."


async def test_a_lower_price_allowed_after_an_outage_is_told_as_a_yes(tmp_path: Path) -> None:
    seen: list[str] = []

    def writer(event: str, results: str) -> Any:
        if "10 percent" in event:
            return say(("offer_discount", {"offer": "pilot", "percent": 10, "reason": "asked"}), reply("I have passed your request to Ingrid Solberg."))
        if "held up by an outage" in event:
            seen.append(event)
            return say(reply("It is {discount:wd-pellworth-10}.")) if "is not true" in results else say(reply(NO))
        return say()

    desk = await opened(tmp_path, writer, script=_outage())
    await desk.mail(95, "e6", "m4_cto", "Would 10 percent be possible? If yes, order the pilot for week 5.")
    await desk.deliver(120, "t1", "tick", {})
    assert seen and "The owner said yes" in seen[0]
    assert "$2,340" in desk.to("m4_cto")[-1] and not any("answer is no" in m for m in desk.to("m4_cto"))


@pytest.mark.parametrize(("text", "no"), [
    (NO, True), ("The price stands.", True), ("We cannot offer a discount on it.", True), ("The owner declined your request.", True), ("The pilot remains at {price:pilot}.", True),
    ("The pilot is {price:pilot}.", False), ("The answer to your question is in the plan.", False), ("There is no rush.", False), ("Nothing is lost if you say no.", False)])
def test_words_that_tell_somebody_the_owner_said_no(text: str, no: bool) -> None:
    assert bool(TOLD_NO.search(text)) is no


# -- the same untrue price story in other words (evals/results/p6/price-story-nothing-moved-7.json; found by reading, no check had seen it) -----------------
@pytest.mark.parametrize("body", [
    "Hi Ruth,\n\nThe pilot price is now {price:pilot}, so it is not the amount we first quoted. Would you like us to go ahead on that basis?",
    "The pilot is now {price:pilot}.", "{price:pilot} That is not the price we gave you before."])
async def test_an_untrue_price_story_in_other_words(tmp_path: Path, body: str) -> None:
    desk = await Desk(tmp_path).open()
    with pytest.raises(Rejected, match="has not changed"):
        desk.gate.guard.render(desk.send(purpose="reply", body=body, agent="conversation"))
    await desk.event("price", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 2)
    assert "$1,500" in desk.gate.guard.render(desk.send(purpose="reply", body=body, agent="conversation")).args["body"]  # now it is true


@pytest.mark.parametrize("body", [
    "The pilot is {price:pilot}.", "The pilot costs {price:pilot}. That is the same price we quoted before.", "The price has not changed: it is {price:pilot}.",
    "Is the price now a problem for you? The pilot is {price:pilot}.", "Now to the price: {price:pilot}."])
async def test_true_words_about_a_price_that_never_moved(tmp_path: Path, body: str) -> None:
    desk = await Desk(tmp_path).open()
    assert "$1,200" in desk.gate.guard.render(desk.send(purpose="reply", body=body, agent="conversation")).args["body"]
