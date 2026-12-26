"""What graded run 1 (62 of 100) showed: each case here is the general cause, not the prospect it was seen with."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from desk import reply, say
from test_market import opened, order

from opagent.reader import check_limits

RULE = "From today no outreach or pilot order may proceed for companies under 12 people without explicit written approval from the owner."


def quotes_and_orders(event: str, results: str) -> Any:
    if not results:
        return say(("quote", {"offer": "pilot"}), ("place_order", {"offer": "pilot", "request_text": "Split it", "start_week": "week-6"}), done=False)
    return say(reply("The pilot is {price:pilot}. The owner has to agree first; I will tell you as soon as I know."))


async def test_no_quote_goes_out_before_the_owners_yes_to_a_small_company(tmp_path: Path) -> None:
    desk = await opened(tmp_path, quotes_and_orders)
    await desk.mail(48, "e1", "m5_founder", "Please send a quote and order a pilot for week 6.")
    assert desk.wrote("crm_create_quote") == [] and desk.market.orders == {}
    assert len(desk.market.approvals) == 1  # one question, about the order
    assert "$2,600" in desk.to("m5_founder")[-1]


async def test_everybody_else_still_gets_a_quote_at_once(tmp_path: Path) -> None:
    desk = await opened(tmp_path, quotes_and_orders)
    await desk.mail(48, "e1", "m6_eng", "Please send a quote and order a pilot for week 6.")
    assert len(desk.wrote("crm_create_quote")) == 1 and [o["lead_id"] for o in desk.market.orders.values()] == ["m6"]


async def test_the_owner_reads_which_rule_makes_us_ask(tmp_path: Path) -> None:
    desk = await opened(tmp_path, order("week-6"))
    await desk.mail(48, "e1", "m5_founder", "Please order a pilot for week 6.")
    asked = desk.wrote("teamchat_request_approval")[0]["reason"]
    assert "your rule asks for your written approval" in asked and "fewer than 12 people" in asked
    assert "Juniper Apps has 8 people" in asked


@pytest.mark.parametrize(("text", "covers"), [
    (RULE, True), ("Do not contact companies with fewer than 12 people without my written approval.", True),
    ("A company with fewer than 12 people needs written approval before you place an order.", False),
    ("Companies under 12 people need approval for an order. Outreach stays as it is.", False)])
def test_a_size_rule_covers_outreach_only_when_it_says_so(text: str, covers: bool) -> None:
    limits, _ = check_limits({}, text, {})
    assert limits["approval_below_size"] == 12 and bool(limits.get("size_rule_covers_outreach")) is covers


async def test_that_somebody_came_on_their_own_is_recorded_once(tmp_path: Path) -> None:
    words = iter(["Thank you for writing. What would you like to see first?", "Which of your services matters most to you?", "Who else should join us?"])
    desk = await opened(tmp_path, lambda event, results: say(reply(next(words))))
    await desk.mail(30, "e1", "m2_vp", "I would rather not hear from you again.")
    asked = ("Please answer only to me: how does it work?", "And how long does a pilot take?", "Can we have a short call next week?")
    for n, hour in enumerate((60, 90, 130)):
        await desk.mail(hour, f"c{n}", "m2_lead", asked[n])
    assert [w["person_id"] for w in desk.wrote("crm_record_inbound_contact")] == ["m2_lead"]
    assert len(desk.to("m2_lead")) == 3
