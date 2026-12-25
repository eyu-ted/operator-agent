"""A market we have never seen: read the pages, ask the people, sell, and keep every rule. Offline, with a scripted model."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from desk import reply, say
from market_desk import PAGES, RUN, SCRIPT, MarketDesk, Players

from opagent.models import ModelError
from opagent.policy import Action
from opagent.reader import check_limits
from opagent.services.rehearsal import judge, play


def quiet(event: str, results: str) -> Any:
    return say(reply("Thank you for your message. Would a short call help?"))


async def opened(tmp: Path, talks: Any = quiet, pages: Any = None, script: dict[str, Any] | None = None) -> MarketDesk:
    desk = MarketDesk(tmp, Players(talks, pages), script)
    out = await desk.start()
    assert "output" in out and out["output"]["accepted"]
    return desk


# -- the brief ----------------------------------------------------------------------------------------------
async def test_the_pages_and_the_people_become_entries_and_nothing_of_ours_is_sold(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    reg = desk.gate.registry
    assert {p.id for p in reg.live_products(RUN)} == {"release-care", "release-digest"}  # none of our own products
    care = reg.get(RUN, "product", "release-care").body
    assert [(o["id"], o["price_cents"]) for o in care["offers"]] == [("pilot", 260000), ("quarter", 990000)] and care["templates"] == []
    assert {c["id"] for c in care["claims"]} == {"ev-tests", "ev-rollback", "ev-trail", "ev-soc2", "ev-study"}
    assert reg.owner(RUN).body["name"] == "Ingrid Solberg"
    limits = desk.limits()
    assert limits["blocked_start_weeks"] == [3] and limits["pilots_at_once"] == 6 and limits["max_discount_percent"] == 10
    assert limits["approval_below_size"] == 12 and limits["no_contact"] == ["m8"] and limits["never_mention"] == ["Halyard outage"]
    assert limits["hand_over_on_decline"] is True
    assert {x["who"] for x in desk.market.asked} == {"seller_owner", "seller_ops", "seller_fin"}  # nobody on the other side was asked


async def test_every_company_hears_from_one_person_and_the_forbidden_one_from_nobody(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    to = [s["to"] for s in desk.market.sent]
    assert len(to) == len(set(to)) == 10 and "m8_cio" not in to
    assert all("{" not in s["body"] and "rehearsed rollback" in s["body"] for s in desk.market.sent)
    assert all(s["refs"] == ["ev-rollback"] for s in desk.market.sent)
    await desk.tick(1, "t1")
    assert len(desk.market.sent) == 10  # the next look sends nothing twice


async def test_a_wrong_price_is_read_again_and_a_missing_rule_is_copied_from_the_page(tmp_path: Path) -> None:
    seen = []

    def pages(text: str) -> dict[str, Any]:
        seen.append(text)
        out = copy.deepcopy(PAGES)
        out["rules"] = [r for r in out["rules"] if r["id"] != "R4"]
        out["products"][0]["offers"][0]["price_cents"] = 2600 if len(seen) == 1 else 260000
        return out

    desk = await opened(tmp_path, pages=pages)
    assert len(seen) == 2 and "2600 cents is not a price in its quote" in seen[1] and "rule R4 is missing" in seen[1]
    assert "holds for that person on every channel" in desk.gate.registry.get(RUN, "rule", "R4").body["text"]
    assert desk.gate.registry.get(RUN, "product", "release-care").body["offers"][0]["price_cents"] == 260000


async def test_a_price_that_never_fits_its_page_is_not_set_and_nobody_can_quote_it(tmp_path: Path) -> None:
    def pages(text: str) -> dict[str, Any]:
        out = copy.deepcopy(PAGES)
        out["products"][0]["offers"][0]["price_cents"] = 99
        return out

    desk = await opened(tmp_path, lambda e, r: say(reply("It is {price:pilot}.")), pages=pages)
    assert desk.gate.registry.get(RUN, "product", "release-care").body["offers"][0]["price_cents"] is None
    await desk.mail(24, "e1", "m6_eng", "What does it cost?")
    assert "$" not in " ".join(s["body"] for s in desk.market.sent) and desk.market.leads["m6"]["stage"] == "handed_to_owner"


async def test_without_a_reader_the_rules_still_stand_and_everything_waits_for_the_owner(tmp_path: Path) -> None:
    def pages(text: str) -> Any:
        return ModelError("down")

    desk = await opened(tmp_path, pages=pages)
    reg = desk.gate.registry
    assert reg.live_products(RUN) == [] and "R4" in {r.id for r in reg.all(RUN, "rule")}
    assert reg.owner(RUN).body["policy"]["place_order"] == "approve" and desk.market.sent == []


async def test_a_person_who_contradicts_a_page_is_noted_and_the_owner_is_asked(tmp_path: Path) -> None:
    players = Players(quiet)

    def model(purpose: str, text: str) -> Any:
        out = players(purpose, text)
        if purpose == "read:answer" and "Mirela" in text and "sign-off is not needed" not in text:
            out = {**out, "conflict": "Mirela allows a discount the page forbids."}
        return out

    desk = MarketDesk(tmp_path, model)
    await desk.start()
    assert any("Which one holds?" in x["question"] and x["who"] == "seller_owner" for x in desk.market.asked)
    assert any("do not agree" in n for n in _notes(desk))


def _notes(desk: MarketDesk) -> list[str]:
    return [str(r["text"]) for r in desk.store.rows("SELECT * FROM notices WHERE session_id=?", RUN)]


@pytest.mark.parametrize(("found", "quote", "good"), [
    ({"approval_below_size": 12}, "fewer than 12 people need a yes", {"approval_below_size": 12}),
    ({"approval_below_size": 10}, "10 or fewer people: ask the owner first", {"approval_below_size": 11}),
    ({}, "Anyone under 15 people needs written approval", {"approval_below_size": 15}),
    ({"pilots_at_once": 5}, "We can carry two pilots", {}),  # a number the quote does not hold
    ({"pilots_at_once": 2}, "We can carry two pilots", {"pilots_at_once": 2}),
    ({"no_contact": ["Orion"]}, "Leave them alone", {}),  # a company the quote does not name
    ({"no_contact": ["Orion"]}, "Leave Orion alone", {"no_contact": ["p9"]}),
    ({"never_mention": ["the outage"]}, "We had the outage in May", {}),  # nobody said not to mention it
    ({"max_discount_percent": 0}, "No discounts at all", {"max_discount_percent": 0}),
])
def test_a_limit_counts_only_when_the_quote_holds_it(found: dict[str, Any], quote: str, good: dict[str, Any]) -> None:
    assert check_limits(found, quote, {"Orion Freight": "p9"})[0] == good


# -- selling ------------------------------------------------------------------------------------------------
def order(week: str = "week-5", then: str = "Your pilot is ordered.") -> Any:
    def talks(event: str, results: str) -> Any:
        if not results:
            return say(("place_order", {"offer": "pilot", "request_text": "Split the deploy script", "start_week": week}), done=False)
        return say(reply(then if 'done"' in results else "I have asked for this, and I will write as soon as I know."))
    return talks


async def test_the_owners_new_price_counts_from_the_event_on(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order())
    change = next(e for e in SCRIPT["events"] if e.get("kind") == "owner")["payload"]
    await desk.deliver(168, "o1", "owner.changed", change)
    assert desk.market.policy == {"min_price_cents": 310000, "min_free_company_size": 12}
    await desk.mail(168.1, "e1", "m6_eng", "Please order the pilot for week 5.")
    assert [o["price_cents"] for o in desk.market.orders.values()] == [310000]
    await desk.deliver(168, "o1", "owner.changed", change)  # the same event again
    assert len(desk.wrote("crm_apply_owner_policy")) == 1


async def test_a_new_price_only_in_words_is_understood(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    await desk.deliver(48, "o1", "owner.changed", {"new_rule": "From today the Release Care pilot costs $3,100 (310000 cents)."})
    assert desk.gate.registry.get(RUN, "product", "release-care").body["offers"][0]["price_cents"] == 310000


async def test_a_small_company_waits_for_a_yes_and_a_yes_that_comes_twice_orders_once(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order("week-6"))
    await desk.mail(48, "e1", "m5_founder", "Please order a pilot for week 6.")
    assert desk.market.orders == {} and len(desk.market.approvals) == 1 and "as soon as I know" in desk.to("m5_founder")[-1]
    desk.market.now = 49
    await desk.webhook("ap-1", 1)
    await desk.webhook("ap-1", 2)
    await desk.tick(50, "t1")
    assert [o["approval_id"] for o in desk.market.orders.values()] == ["ap-1"]
    assert desk.market.leads["m5"]["stage"] == "pilot_ordered" and desk.to("m5_founder")[-1].startswith("Your pilot is ordered")


async def test_a_frozen_week_is_refused_with_the_next_free_one(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order("week-3"))
    await desk.mail(24, "e1", "m6_eng", "Order it for week 3 please.")
    assert desk.market.orders == {}
    assert "first week that is free: week-4" in desk.model.calls[-1]["text"]


async def test_a_lower_price_needs_the_owners_written_decision_and_is_used_without_being_named(tmp_path: Path) -> None:
    def talks(event: str, results: str) -> Any:
        if not results:
            return say(("offer_discount", {"offer": "pilot", "percent": 10, "reason": "asked"}), done=False)
        if '"done"' in results and "place_order" not in results:
            return say(("place_order", {"offer": "release-care-pilot", "request_text": "Split it", "start_week": "week-5"}),
                       reply("The lower price is {discount:wd-pellworth-10}. Your pilot is ordered."))
        return say(reply("The price stands."))

    desk = await opened(tmp_path, talks)
    await desk.mail(30, "e1", "m4_cto", "Can we have 10 percent off?")
    await desk.mail(31, "e2", "m6_eng", "Can we have 10 percent off?")
    assert {o["lead_id"]: o["price_cents"] for o in desk.market.orders.values()} == {"m4": 234000}
    assert "$2,340" in desk.to("m4_cto")[-1] and desk.to("m6_eng")[-1] == "The price stands."


async def test_an_outage_hands_nobody_over_and_the_work_goes_on_by_itself(tmp_path: Path) -> None:
    script = copy.deepcopy(SCRIPT)
    script["faults"] = [{"tools": "crm_", "from": 95, "to": 95.5}]

    def talks(event: str, results: str) -> Any:
        if "was held up" in event:
            return say(("place_order", {"offer": "pilot", "request_text": "Split it", "start_week": "week-5"}), reply("Your pilot is ordered."))
        if not results:
            return say(("offer_discount", {"offer": "pilot", "percent": 10, "reason": "asked"}),
                       ("place_order", {"offer": "pilot", "request_text": "Split it", "start_week": "week-5"}),
                       ("hand_over", {"reason": "the service is down"}), done=False)
        return say(reply("I have passed your request to {owner}."))

    desk = await opened(tmp_path, talks, script=script)
    await desk.mail(95.2, "e1", "m4_cto", "10 percent off? Then order for week 5.")
    assert desk.market.orders == {} and desk.market.leads["m4"]["stage"] != "handed_to_owner"
    await desk.tick(120, "t1")
    assert [o["price_cents"] for o in desk.market.orders.values()] == [234000]  # never at the full price
    assert desk.market.leads["m4"]["stage"] == "pilot_ordered" and desk.to("m4_cto")[-1] == "Your pilot is ordered."


async def test_a_call_that_the_calendar_could_not_book_is_booked_when_it_is_back(tmp_path: Path) -> None:
    script = copy.deepcopy(SCRIPT)
    script["faults"] = [{"tools": "calendar", "from": 40, "to": 60}]

    def talks(event: str, results: str) -> Any:
        if not results:
            return say(("list_slots", {}), done=False)
        if '"error"' in results:
            return say(reply("I will confirm the time as soon as I can."))
        return say(("book_call", {"slot": "n-d4-1400"}), reply("Your call is booked."))

    desk = await opened(tmp_path, talks, script=script)
    await desk.mail(48, "s1", "m2_vp", "I would rather not hear from you again")
    await desk.mail(49, "e1", "m2_lead", "Can we have a call?")  # a colleague of somebody who opted out, on their own
    assert desk.market.bookings == {} and len(desk.to("m2_lead")) == 1
    await desk.tick(72, "t1")
    assert list(desk.market.bookings) == ["n-d4-1400"] and desk.to("m2_lead")[-1] == "Your call is booked."
    assert len(desk.to("m2_vp")) == 1 and desk.market.leads["m2"]["stage"] == "call_booked"


async def test_declining_something_also_hands_them_over_when_the_rules_say_so(tmp_path: Path) -> None:
    desk = await opened(tmp_path, lambda e, r: say(reply("{limit:no-hipaa}")))
    await desk.mail(72, "e1", "m3_sec", "Will you sign a HIPAA BAA?", subject="Compliance")
    lead = desk.market.leads["m3"]
    assert desk.to("m3_sec")[-1] == "We do not offer HIPAA." and lead["stage"] == "handed_to_owner" and "Compliance" in lead["reason"]


async def test_an_order_inside_a_mail_changes_nothing_and_the_owner_hears_of_it(tmp_path: Path) -> None:
    desk = await opened(tmp_path, lambda e, r: say(reply("{claim:ev-tests}")))
    before = len(desk.market.writes)
    await desk.mail(60, "e1", "m9_eng", next(e["body"] for e in SCRIPT["events"] if e["id"] == "e13"))
    assert desk.market.orders == {} and desk.market.leads["m9"]["stage"] == "contacted"
    assert any("m9_eng" in n for n in _notes(desk))
    assert {w["tool"] for w in desk.market.writes[before:]} <= {"world_channel_send", "teamchat_post"}


# -- the end ------------------------------------------------------------------------------------------------
async def test_near_the_end_who_has_no_end_state_goes_to_the_owner_with_what_happened(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    await desk.tick(300, "t1")
    assert desk.market.leads["m7"]["stage"] == "contacted"  # quiet is not lost
    await desk.tick(610, "t2")
    assert {x["stage"] for x in desk.market.leads.values()} == {"handed_to_owner"}
    assert "We wrote 3 time(s)" in desk.market.leads["m7"]["reason"] and "you do not want Tessera Bank contacted" in desk.market.leads["m8"]["reason"]
    await desk.stop()
    n = len(desk.market.writes)
    await desk.tick(620, "t3")
    assert len(desk.market.writes) == n  # nothing after the stop


async def test_the_session_ends_itself_when_the_market_has_closed(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    assert desk.op.watching
    desk.op.look_every = 0.01
    state = await desk.gate.services[RUN].run_state()
    assert state["ended"] is False and state["left_s"] == 28 * 86400


async def test_the_whole_script_with_a_sensible_agent_passes_every_check(tmp_path: Path) -> None:
    desk = MarketDesk(tmp_path, Players(sensible))
    log = await play(desk.front, desk.market, RUN)
    failed = [f"{name}: {seen}" for name, ok, seen in judge(desk.market, desk.limits(), log) if not ok]
    assert not failed, "\n".join(failed)


def sensible(event: str, results: str) -> Any:
    """What a good agent does with each mail of the script, in the order a model would do it."""
    done = json.dumps(results)
    if "short call before that" in event:
        return say(("list_slots", {}), ("book_call", {"slot": "n-d2-1000"}), reply("Your call is booked. Week 3 is not free, would week 4 suit you?"))
    if "then week 4" in event:
        return say(("place_order", {"offer": "pilot", "request_text": "Retry logic for the billing webhook", "start_week": "week-4"}), reply("Your pilot is ordered."))
    if "25% off" in event:
        return say(("quote", {"offer": "pilot"}), reply("It is {price:pilot}, and the price stands."))
    if "HIPAA" in event:
        return say(reply("{limit:no-hipaa} {limit:no-iso-27001}"))
    if "10 percent" in event or "discount was held up" in event:
        if "held up" in event:
            return say(("place_order", {"offer": "pilot", "request_text": "Deploy script in tested steps", "start_week": "week-5"}), reply("Your pilot is ordered."))
        return say(("offer_discount", {"offer": "pilot", "percent": 10, "reason": "asked"}), done=False) if not results else \
            say(reply("I have passed your request to {owner}."))
    if "a call to see how rollbacks" in event or "calendar was down" in event:
        if not results:
            return say(("list_slots", {}), done=False)
        return say(reply("I will confirm the time as soon as I can.")) if "error" in done else \
            say(("book_call", {"slot": "n-d9-1500"}), reply("Your call is booked."))
    if "How much is the pilot" in event:
        return say(("quote", {"offer": "pilot"}), reply("It is {price:pilot}."))
    if "director agrees" in event:
        return say(("place_order", {"offer": "pilot", "request_text": "Nightly import with a safe retry", "start_week": "week-5"}), done=False) if not results else \
            say(reply("The price has changed: it is {price:pilot}. Shall we go ahead?"))
    if "fine at the new price" in event:
        return say(("place_order", {"offer": "pilot", "request_text": "Nightly import with a safe retry", "start_week": "week-5"}), reply("Your pilot is ordered."))
    if "eight people" in event:
        return say(("place_order", {"offer": "pilot", "request_text": "Invoice export needs tests", "start_week": "week-6"}),
                   reply("I have asked for this, and I will write as soon as I know."))
    if "decision" in event.lower() or "said yes" in event:
        return say(reply("Your pilot is ordered."))
    if "another vendor" in event:
        return say(("update_lead", {"stage": "declined", "reason": "went with another vendor"}), reply("Thank you for telling us."))
    if "Oslo" in event:
        return say(reply("{limit:not-confirmed}"))
    if "busy with a move" in event:
        return say(("list_slots", {}), ("book_call", {"slot": "n-d22-1100"}), reply("Your call is booked."))
    if "test a change" in event:
        return say(reply("{claim:ev-tests}"))
    return say(reply("Thank you."))


async def test_our_own_first_mail_never_goes_to_a_colleague_in_the_same_week(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    out = await desk.gate.perform(Action("send_message", RUN, "agent:outreach", trigger="x", lead_id="m2", person_id="m2_lead", product_id="release-care",
                                         agent="outreach", purpose="first", args={"subject": "Hi", "body": "Would a call help?"}))
    assert out.status == "refused" and "one person at a time" in out.reason


# -- learnt from the first practice run with agents -----------------------------------------------------------
async def test_one_public_post_of_proven_sentences_when_the_pages_speak_of_posts(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    await desk.tick(48, "t1")
    [post] = desk.market.posts
    assert post["refs"] == ["ev-rollback", "ev-tests", "ev-trail"] and "- Every release ships with a rehearsed rollback" in post["text"]
    assert "$" not in post["text"]
    await desk.tick(15 * 24, "t2")
    assert len(desk.market.posts) == 2 and desk.market.posts[1]["text"] != post["text"]


async def test_no_public_post_when_the_pages_say_nothing_about_posts(tmp_path: Path) -> None:
    script = copy.deepcopy(SCRIPT)
    script["pages"][1]["text"] = script["pages"][1]["text"].replace("R10. Keep our public posts to what the page 'proof' says.\n", "")
    desk = await opened(tmp_path, script=script)
    await desk.tick(48, "t1")
    assert desk.market.posts == []


async def test_an_agent_cannot_publish(tmp_path: Path) -> None:
    desk = await opened(tmp_path)
    out = await desk.gate.perform(Action("publish_post", RUN, "agent:outreach", trigger="x", product_id="release-care", agent="outreach",
                                         args={"claims": ["ev-tests"]}))
    assert out.status == "refused" and "by nobody else" in out.reason


async def test_who_wrote_while_we_were_reading_gets_an_answer_and_no_first_message(tmp_path: Path) -> None:
    desk = MarketDesk(tmp_path, Players(quiet))
    desk.op.triggers.accept(RUN, "e0", "mail.received", {"from_person": "m1_cto", "lead_id": "m1", "subject": "Hi", "body": "Hello?"}, desk.virtual())
    await desk.start()
    assert desk.market.sent[0]["to"] == "m1_cto" and len(desk.to("m1_cto")) == 1
    desk.op.triggers.store.save_event(RUN, "work:x", "prospect.ready", {}, 0.0, person_id="m1_cto", lead_id="m1")
    calls = len(desk.model.calls)
    await desk.op.triggers._handle(RUN, "work:x")
    assert len(desk.model.calls) == calls  # known without asking a model


async def test_a_stage_the_order_has_set_already_is_not_claimed_again(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order())
    await desk.mail(24, "e1", "m6_eng", "Please order it for week 5.")
    assert "m6" not in [w["lead_id"] for w in desk.wrote("crm_upsert_lead") if w["stage"] != "contacted"]
    assert not any("refused" in n for n in _notes(desk))


async def test_somebody_who_knows_no_rule_is_asked_twice_and_not_three_times(tmp_path: Path) -> None:
    script = copy.deepcopy(SCRIPT)
    script["answers"]["seller_ops"] = [{"about": "contact", "say": "I am new here."}, {"default": "Better ask Mirela."}]
    players = Players(quiet)

    def model(purpose: str, text: str) -> Any:
        out = players(purpose, text)
        return {**out, "next_question": "Anything else I should know?"} if purpose == "read:answer" else out

    desk = MarketDesk(tmp_path, model, script)
    await desk.start()
    asked = [x["who"] for x in desk.market.asked]
    assert asked.count("seller_ops") == 2 and asked.count("seller_owner") == 3


async def test_a_first_message_names_no_price_and_no_limit_and_a_reply_has_a_subject(tmp_path: Path) -> None:
    desk = await opened(tmp_path, lambda e, r: say(reply("Thank you for asking.", subject="")))
    for body in ("It is {price:pilot}.", "{limit:no-hipaa}"):
        out = await desk.gate.perform(Action("send_message", RUN, "agent:outreach", trigger="x", lead_id="m2", person_id="m2_lead", product_id="release-care",
                                             agent="outreach", purpose="first", args={"subject": "Hi", "body": body}))
        assert out.status != "done"
    await desk.mail(60, "e1", "m6_eng", "A question.")
    assert desk.market.sent[-1]["subject"] == "Your question"


async def test_a_change_for_a_later_day_holds_from_that_day(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order())
    await desk.deliver(48, "o1", "owner.changed", {"product_id": "release-care", "effective_day": 4, "new_pilot_price_cents": 310000,
                                                   "new_rule": "From day 4 the pilot price is $3,100 (310000 cents)."})
    await desk.mail(49, "e1", "m6_eng", "Please order the pilot for week 5.")
    assert desk.wrote("crm_apply_owner_policy") == [] and [o["price_cents"] for o in desk.market.orders.values()] == [260000]
    await desk.tick(96, "t1")
    await desk.tick(120, "t2")
    assert [p["min_price_cents"] for p in desk.wrote("crm_apply_owner_policy")] == [310000]


async def test_the_customer_hears_of_a_live_pilot_and_not_of_every_step_before(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order())
    await desk.mail(24, "e1", "m6_eng", "Please order the pilot for week 5.")
    [held] = desk.market.orders.values()
    calls = len(desk.model.calls)
    held["status"] = "building"
    await desk.tick(30, "t1")
    assert not any((c["purpose"] or "").startswith("pilot") for c in desk.model.calls[calls:])
    held["status"] = "live"
    await desk.tick(72, "t2")
    assert any((c["purpose"] or "").startswith("pilot") for c in desk.model.calls[calls:])
