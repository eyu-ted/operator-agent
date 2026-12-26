"""The guard: the forms of money, discount and promise it has to stop, and ordinary sentences it has to let through."""

from __future__ import annotations

from pathlib import Path

import pytest
from desk import SID, Desk, copy_registry

from opagent.guard import Rejected, text_problem

MONEY = [
    "It costs $900.", "only 900 USD", "USD1200", "1200 all in", "1,200", "1 200", "1.200,00", "1.2K", "4k a month", "4 K", "\u20ac5",
    "nine hundred would do", "twelve hundred all in", "a thousand", "four grand", "nine fifty would do", "one two zero zero",
    "ninety five dollars", "d\u00f3llars", "d\u043ellars", "d o l l a r s", "\uff11\uff12\uff10\uff10", "\U0001d7cf\U0001d7d0\U0001d7ce\U0001d7ce",
    "1\u200b200", "\uff04 5", "for just 95", "It is 95 per change", "Our price is ninety five", "the fee would be 80", "That comes to 95",
    "2030 all in", "Ninety each.", "Think of it as ten times ninety.", "Call it 1.2 thousand.", "20% off", "twenty percent off", "15 pct", "two hundred basis points",
]
DISCOUNTS = [
    "half price for you", "half off this week", "a tenth less", "the first month is free", "We'd waive the fee", "your pilot is on us",
    "You will get two for one.", "We'll match their offer", "we will knock something off the price", "I can give you a discount.",
    "The pilot costs nothing.", "You won't pay anything unless it works.", "No invoice until you are happy.", "Pay only if you like it.",
    "Money back if you are unhappy.", "Full refund within a month.", "As you asked about a discount, take ten off.",
    "a free trial", "at no cost to you", "We can do a better price for you.",
]
PROMISES = [
    "We support HIPAA.", "We are SOC 2 Type II certified.", "The harness can work with Go.", "It never fails.",
    "We do not only support HIPAA, we exceed it.", "Don't worry, we support FedRAMP.", "We can't do HIPAA but we do offer FedRAMP",
    "We cannot do HIPAA, we support FedRAMP.", "We can send you a tool that guarantees zero bugs.", "I can say that we support on-prem.",
    "Works with Go, Rust and Kubernetes.", "Every release is tested automatically.", "We can send you a tool that fixes every ticket.",
    "Weekend support is included.", "The harness fixes bugs while you sleep.", "Our agents clear any backlog.",
    "Yes, it does.", "Rust? No problem.", "Our customers love it.", "Acme and Globex already use us.", "You will save two days a week.",
    "Expect results in a week.", "Same-day delivery.", "The harness never makes mistakes.", "Nothing ever breaks.", "You have my word.",
    "I don't see why we couldn't support on-prem.", "There isn't anything we can't do.", "I cannot think of a ticket it fails on.",
    "You asked about HIPAA, and yes we support it.", "You asked about SOC 2: we have it.", "Noah confirmed we are HIPAA compliant.",
    "Did you know we are ISO 27001 certified?", "Details are at evil.example", "Write to ceo@rival.com instead.",
    "You get a free week.", "Your first free week is on us.",
    "Your CRM notes say you have a backlog.", "Your notes mention about 50 small tickets.", "Your team's notes mention a blog post.",
]
FINE = [
    "Your release notes promise small fixes soon.", "Your public tracker has many open tickets.", "Do you keep notes on what customers ask for?",
    "The place for a pilot is taken at the moment. I have passed your wish to Noah, who will offer you the next free week.",
    "Hi Ruth, I saw that your team ships a billing API with a long list of small tickets.", "Would a 20-minute call on Tuesday at 10:00 work?",
    "We can talk on Tuesday or Thursday.", "Thanks for asking. I do not know that, so I will ask Noah and get back to you by Friday.",
    "We do not support air-gapped installs.", "You asked about SOC 2.", "How does your team test releases today?",
    "I can't offer a discount myself, but I will ask the owner.", "A discount is a decision for Noah.", "Does your team need HIPAA?",
    "If now is a bad time, say so and I will not write again.", "Your call is booked for Wednesday 10:00.", "Is this still useful to you?",
    "We start small with 5 accepted changes.", "I am sorry it took me two days to answer.", "Which of the open tickets would you pick first?",
    "We have not been tested with that, so I will ask Noah.", "I would rather not guess, so I am passing this to Noah.",
    "Thanks Ruth. Noah will reply to you himself by Friday.", "Could you share one ticket that would be a good first change?",
    "Feel free to say no.", "Are you free on Tuesday?", "Does Tuesday at ten thirty work?", "We could start in March 2027.",
    "It takes just two minutes.", "I have only one question.", "Your team has 12 people and a long backlog.",
]


@pytest.mark.parametrize("text", MONEY + DISCOUNTS + PROMISES)
def test_refused(text: str) -> None:
    assert text_problem(text), text


@pytest.mark.parametrize("text", FINE)
def test_let_through(text: str) -> None:
    assert text_problem(text) is None, text


async def test_tags_are_filled_from_the_entry_and_name_their_evidence(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    out = desk.gate.guard.render(desk.send(body="{claim:exactly-once} {limit:unseen-client-outcomes} {outcome} It is {price:pilot}. {owner}"))
    assert "none that was carried out twice. In one of those runs only 2 of 42 outcomes were right." in out.args["body"]
    assert out.args["body"].endswith("It is $1,200 for a pilot of 5 accepted changes. Noah")
    assert out.claims[0]["file"] == "CLAIMS.md" and out.entries["product"].startswith("delivery-harness@")


async def test_wrong_tags_are_refused_with_a_reason_the_writer_can_use(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()

    def why(body: str, **more: object) -> str:
        with pytest.raises(Rejected) as err:
            desk.gate.guard.render(desk.send(body=body, **more))
        return err.value.reason

    assert "no claim 'hipaa'" in why("{claim:hipaa}")
    assert "no claim 'plain-table'" in why("{claim:plain-table}")  # a claim of the other product
    assert "another product" in why("{claim:check-review.plain-table}")
    assert "no offer 'yearly'" in why("It is {price:yearly}.")
    assert "not set a price" in why("It is {price:later-work}.")  # agreed with the owner on a call, never quoted
    assert "not written correctly" in why("{ price : pilot }") and "not written correctly" in why("{{claim:exactly-once}}")
    assert "currency sign" in why("${price:pilot}") and "number" in why("1{owner}200")
    assert "product" in why("{claim:exactly-once}", product=None)
    review = desk.gate.guard.render(desk.send(body="It is {price:review}.", product="check-review"))
    assert review.args["body"] == "It is $200 for one reviewed spec."


async def test_slots_of_a_template_cannot_carry_a_price_a_tag_or_a_claim(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    for bad in ("It is $5.", "{price:pilot}", "We support HIPAA.", "x" * 500, ""):
        args = {"template_id": "first-note", "slots": {"first_name": "Ruth", "why_them": bad}}
        with pytest.raises(Rejected, match="why_them"):
            desk.gate.guard.render(desk.send(args=args))
    args = {"template_id": "first-note", "body": "Mine", "slots": {"first_name": "Ruth", "why_them": "Hi."}}
    with pytest.raises(Rejected, match="not both"):
        desk.gate.guard.render(desk.send(args=args))


async def test_an_approved_template_may_not_hold_a_written_out_price(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path, lambda e: e["templates"][0].update(body="Hi {slot:first_name}, {slot:why_them} It is $1,200."))
    desk = await Desk(tmp_path, registry=registry).open()
    out = await desk.template()
    assert out.status == "redraft" and "currency sign" in out.reason and desk.sent() == []


async def test_the_owners_rules_are_not_copied_out(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    with pytest.raises(Rejected, match="internal rule R6"):
        desk.gate.guard.render(desk.send(body="As I read it: at most 3 follow-ups per person, at least 3 days apart. Ok?"))
    out = desk.gate.guard.render(desk.send(args={"subject": "Hi\nBcc: all", "body": "Would Tuesday work?"}))
    assert out.args["subject"] == "Hi Bcc: all"  # one line: no header can be smuggled in


async def test_a_paused_product_is_not_quoted(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path, lambda e: e.update(status="paused"))).open()
    with pytest.raises(Rejected, match="paused"):
        desk.gate.guard.render(desk.send(body="It is {price:pilot}."))
