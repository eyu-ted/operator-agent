"""What our own business needs, next to a market we were sent into: templates the owner approves, follow-up plans with a forecast, facts that
replace each other, promises that end, the wish to be forgotten, and two products delivered in two ways. Offline, with a scripted model."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from desk import LEADS, SID, Desk, copy_registry, day, edit, reply, say

from opagent.context import Task
from opagent.guard import Rejected
from opagent.pipeline import asks_to_be_forgotten
from opagent.plans import ROOM
from opagent.policy import Action
from opagent.registry import template_words
from opagent.store import DAY, Store

ALOUD = "send_new_text"  # a policy the tests loosen, so that a follow-up needs no yes


def aloud(tmp: Path, **more: Any) -> Path:
    registry = copy_registry(tmp, **more)
    edit(registry, "owners/owner.yaml", lambda o: o["policy"].update({ALOUD: "act_and_notify"}))
    return registry


async def tick(desk: Desk, at: float) -> None:
    await desk.event(f"tick-{at}", "tick", {}, at)


# -- templates ----------------------------------------------------------------------------------------------------------------------------
async def test_a_proposed_template_is_asked_for_once_and_used_only_after_the_yes(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, ask_templates=True).open()
    asked = desk.world.done("request_approval")
    assert len(asked) == 2 and all("use_template" in a["args"]["subject"] and "{claim:" not in "" for a in asked)
    assert any("I run a small service" in a["args"]["reason"] for a in asked)  # the owner reads the words themselves
    assert (await desk.template()).status == "waiting"  # not approved: a message in these words waits for a yes of its own
    await tick(desk, 1)
    assert len([a for a in desk.world.done("request_approval") if "use_template" in a["args"]["subject"]]) == 2  # not asked again
    for a in list(desk.world.state["approvals"]):
        desk.world.decide(a)
    await tick(desk, 2)
    entry = desk.registry.get(SID, "product", "delivery-harness")
    assert [t["status"] for t in entry.body["templates"]] == ["approved", "approved"] and all("ap_" in t["approved_at"] for t in entry.body["templates"])
    assert (await desk.template("daniel")).status == "done"


async def test_a_yes_to_a_template_covers_only_the_words_the_owner_read(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    edit(registry, "products/delivery-harness.yaml", lambda e: [t.update(status="proposed") for t in e["templates"]])
    desk = await Desk(tmp_path, registry=registry, ask_templates=True).open()
    edit(registry, "products/delivery-harness.yaml", lambda e: e["templates"][0].update(body=e["templates"][0]["body"] + "\nP.S. Reply soon."))
    for a in list(desk.world.state["approvals"]):
        desk.world.decide(a)
    desk.registry.load_files(SID)
    await tick(desk, 1)
    first, second = desk.registry.get(SID, "product", "delivery-harness").body["templates"]
    assert first["status"] == "proposed" and second["status"] == "approved"
    assert any("P.S. Reply soon." in a["args"]["reason"] for a in desk.world.done("request_approval"))  # the new words are asked for


async def test_an_approved_template_stays_approved_when_its_file_is_read_again(tmp_path: Path) -> None:
    registry = copy_registry(tmp_path)
    edit(registry, "products/delivery-harness.yaml", lambda e: [t.update(status="proposed") for t in e["templates"]])
    desk = await Desk(tmp_path, registry=registry, ask_templates=True).open()
    for a in list(desk.world.state["approvals"]):
        desk.world.decide(a)
    await tick(desk, 1)
    edit(registry, "products/delivery-harness.yaml", lambda e: e.update(version=e["version"] + 1))
    desk.registry.load_files(SID)
    await tick(desk, 2)
    assert [t["status"] for t in desk.registry.get(SID, "product", "delivery-harness").body["templates"]] == ["approved", "approved"]
    assert len(desk.world.done("request_approval")) == 2


async def test_only_code_can_put_a_template_before_the_owner(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    t = desk.registry.get(SID, "product", "delivery-harness").body["templates"][0]
    out = await desk.gate.perform(Action("use_template", SID, "agent:outreach", trigger="x", product_id="delivery-harness", agent="outreach",
                                         args={"template_id": t["id"], "words": template_words(t)}))
    assert out.status == "refused" and "only code" in out.reason


# -- follow-ups that say something new --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("body", "why"), [
    ("Would a call on Tuesday work?", "you wrote"),
    ("{claim:hidden-checks} Is that a point for you?", "read {claim:hidden-checks} before"),
])
async def test_a_follow_up_repeats_neither_words_nor_claims(tmp_path: Path, body: str, why: str) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    assert (await desk.gate.perform(desk.send(body="{claim:hidden-checks} Would a call on Tuesday work?"))).ok
    desk.at(4)
    out = await desk.gate.perform(desk.send(purpose="follow_up", trigger="f1", body=body, source="agent:outreach"))
    assert out.status == "redraft" and why in out.reason
    assert (await desk.gate.perform(desk.send(purpose="follow_up", trigger="f1", body="How do you plan small tickets today?"))).ok


async def test_the_same_template_goes_out_once_and_an_answer_may_repeat(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    await desk.template()
    desk.at(4)
    assert (await desk.template(purpose="follow_up", trigger="f1")).ok
    desk.at(8)
    again = await desk.template(purpose="follow_up", trigger="f2")
    assert again.status == "redraft" and "this template before" in again.reason
    await desk.mail("e1", "ruth", "What was that about the checks again?", at=9)
    out = await desk.gate.perform(desk.send(purpose="reply", trigger="e1", in_reply_to="e1", body="{claim:hidden-checks}", source="agent:conversation",
                                            agent="conversation"))
    assert out.status in ("done", "already_done")  # they asked: the same claim is an answer now


# -- the forecast -----------------------------------------------------------------------------------------------------------------------------
async def many(desk: Desk, n: int) -> list[str]:
    for i in range(n):
        desk.pipeline.add_lead(SID, f"c{i}", f"Company {i}", 10)
        desk.pipeline.set(SID, f"c{i}", product_id="delivery-harness")
        desk.pipeline.add_person(SID, f"p{i}", f"c{i}", f"Person {i}", "CTO")
        assert (await desk.gate.perform(Action("send_message", SID, "agent:outreach", trigger=f"first:p{i}", lead_id=f"c{i}", person_id=f"p{i}", agent="outreach",
                                               product_id="delivery-harness", purpose="first", args={"subject": "Hi", "body": f"Would a call help, number {i}?"}))).ok
    return [f"p{i}" for i in range(n)]


async def follow_up(desk: Desk, person: str, at: float, trigger: str = "f1", last: bool = False) -> str | None:
    """As the heartbeat does it: the plan first, then the message."""
    desk.at(at)
    plan = desk.op.triggers.plans.assign(SID, person, f"{trigger}:{person}", last)
    if plan is None:
        return None
    lead = (desk.pipeline.person(SID, person) or {})["lead_id"]
    await desk.gate.perform(Action("send_message", SID, "agent:outreach", trigger=f"{trigger}:{person}", lead_id=lead, person_id=person, agent="outreach",
                                   product_id="delivery-harness", purpose="follow_up", args={"subject": "Hello", "body": f"How are your {trigger} tickets, {person}?"}))
    return plan[0]


async def test_a_wrong_forecast_changes_what_the_next_follow_ups_say(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    people = await many(desk, ROOM + 1)
    assert [await follow_up(desk, p, 4) for p in people[:ROOM]] == ["easy-question"] * ROOM  # the best guess in the registry
    made = desk.store.rows("SELECT * FROM plans")[0]
    assert made["forecast"] == 15 and made["scored_at"] is None  # written down before anybody could answer
    assert desk.op.triggers.plans.score(SID) == []  # nobody can say yet
    desk.at(9)
    assert desk.op.triggers.plans.score(SID) == ["plan 1 scored: worse"]
    plan = desk.store.rows("SELECT * FROM plans")[0]
    assert (plan["sent"], plan["replies"], plan["verdict"]) == (ROOM, 0, "worse")
    assert await follow_up(desk, people[ROOM], 9) == "one-proof"  # the same person with the old forecast would have got the question
    learnt = desk.memory.read(SID, "work", "session", "forecast:easy-question")
    assert len(learnt) == 1 and "we expected 1.2 answers from 8" in learnt[0]["text"] and "next we prefer one-proof" in learnt[0]["text"]


async def test_answers_raise_a_forecast_and_an_opt_out_is_no_answer(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    people = await many(desk, ROOM)
    for p in people:
        await follow_up(desk, p, 4)
    for i, p in enumerate(people[:4]):
        lead = (desk.pipeline.person(SID, p) or {})["lead_id"]
        await desk.event(f"m{i}", "mail.received", {"from_person": p, "lead_id": lead, "subject": "Re", "body": "Stop emailing me." if i == 3 else f"Tell me more, {p}."}, 5)
    desk.at(9)
    assert desk.op.triggers.plans.score(SID) == ["plan 1 scored: better"]
    plan = desk.store.rows("SELECT * FROM plans")[0]
    assert plan["replies"] == 3
    entry = desk.registry.get(SID, "approach", "easy-question")
    assert desk.op.triggers.plans.expect(SID, entry)[0] == round((15 * 10 + 300) / 18, 1)


async def test_nobody_gets_a_mail_that_is_not_worth_their_time(tmp_path: Path) -> None:
    registry = aloud(tmp_path)
    edit(registry, "approaches/follow-ups.yaml", lambda ways: [w.update(expect_percent=3) for w in ways])
    desk = await Desk(tmp_path, registry=registry).open()
    await desk.template()
    writers = len(desk.model.calls)
    await tick(desk, 4)
    assert len(desk.sent()) == 1 and len(desk.model.calls) == writers + 1  # the lead agent's look, no writer
    assert any(t["step"] == "forecast" and t["outcome"] == "not worth it" for t in desk.traces())


async def test_the_way_to_write_reaches_the_writer_and_stays_after_a_restart(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    await desk.template()
    desk.model.answers = [lambda p, t: say(reply("How do you plan small tickets?")) if p.startswith("outreach") else say()]
    await tick(desk, 4)
    prompt = next(c["text"] for c in desk.model.calls if c["purpose"] == "outreach:follow_up.due")
    assert "Ask one question about how their team does this today" in prompt
    again = Desk(tmp_path, registry=tmp_path / "reg" / "registry", world=desk.world)
    trigger = again.store.run("SELECT trigger_ref FROM plan_sends")[0][0]
    assert again.op.triggers.plans.assign(SID, "ruth", trigger, last=False)[0] == "easy-question"  # type: ignore[index]
    assert again.store.run("SELECT COUNT(*) FROM plan_sends")[0][0] == 1


# -- memory ----------------------------------------------------------------------------------------------------------------------------------
async def test_a_newer_fact_takes_the_place_of_the_older_one(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("remember", {"about": "budget", "text": "$1,000 a quarter"}), reply("Thank you.")),
                      say(("remember", {"about": "budget", "text": "$2,000 a quarter"}), ("remember", {"about": "need", "text": "small tickets"}), reply("Good."))).open()
    await desk.mail("e1", "ruth", "We have a little money.")
    await desk.mail("e2", "ruth", "It is more now.", at=2)
    now = {m["kind"]: m["text"] for m in desk.memory.read(SID, "prospect", "ruth")}
    assert now == {"fact:budget": "$2,000 a quarter", "fact:need": "small tickets"}
    assert [bool(m["replaced_by"]) for m in desk.memory.read(SID, "prospect", "ruth", "fact:budget", history=True)] == [True, False]
    ctx = await desk.op.executor.context.build(desk.registry.get(SID, "agent", "conversation"), Task(SID, "conversation", "e2", "mail.received", "p1", "ruth", event_id="e2"))
    assert "budget: $2,000 a quarter" in ctx.text and "$1,000 a quarter" not in ctx.text


async def test_a_kept_promise_leaves_the_list_and_only_our_own_can_be_closed(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(reply("I will send you the table on Thursday."))).open()
    await desk.mail("e1", "ruth", "Can I see one?")
    number = desk.memory.promises(SID, "ruth")[0]["id"]
    desk.model.answers = [say(("keep_promise", {"id": number}), reply("Is there more you need?"))]
    await desk.mail("e2", "daniel", "Hello?", at=2)
    assert len(desk.memory.promises(SID, "ruth")) == 1  # somebody else's conversation cannot close it
    desk.model.answers = [say(("keep_promise", {"id": number}), reply("Here it is."))]
    await desk.mail("e3", "ruth", "And?", at=3)
    assert desk.memory.promises(SID, "ruth") == []


@pytest.mark.parametrize(("text", "wanted"), [
    ("Please delete everything you have about me.", True), ("I never asked. Remove my contact details.", True), ("Please forget me.", True),
    ("How do you delete my data?", False), ("Our nightly job has to delete our records.", False), ("> delete my data\nWhat does it cost?", False),
    ("Please forget us not.", False),
])
def test_the_wish_to_be_forgotten_in_plain_words(text: str, wanted: bool) -> None:
    assert asks_to_be_forgotten(text) is wanted


async def test_who_asks_to_be_forgotten_is_opted_out_and_their_words_are_gone_everywhere(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, say(("remember", {"text": "likes SECRETNAME"}), reply("Thank you."))).open()
    await desk.gate.perform(desk.send(body="Would a call on Tuesday suit you, SECRETNAME?"))  # it waits for the owner, who was shown the words
    await desk.mail("e1", "ruth", "I am SECRETNAME.")
    await desk.mail("e2", "ruth", "SECRETNAME here: please delete everything you have about me.", at=2)
    assert desk.pipeline.opted_out(SID, "ruth") and len(desk.world.done("record_opt_out")) == 1
    everything = json.dumps([desk.store.run(f"SELECT * FROM {t}") for t in ("memory", "events", "outbox", "commitments", "checkpoints", "people", "accepted")])
    assert "SECRETNAME" not in everything and '"Ruth"' not in json.dumps(desk.store.run("SELECT name FROM people"))
    assert any(t["step"] == "forget" for t in desk.traces()) and "SECRETNAME" not in json.dumps(desk.traces())
    assert (await desk.gate.perform(desk.send(trigger="later"))).status == "refused"


# -- the owner --------------------------------------------------------------------------------------------------------------------------------
async def test_the_owners_no_reaches_the_next_draft_with_its_reason(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    await desk.gate.perform(desk.send())
    desk.world.decide("ap_1", "rejected", note="I know her. I will write myself.")
    await desk.op.triggers.decided(SID, "ap_1", {"status": "rejected"})
    assert desk.sent() == []
    ctx = await desk.op.executor.context.build(desk.registry.get(SID, "agent", "outreach"), Task(SID, "outreach", "x", "prospect.ready", "p2", "daniel"))
    assert "I will write myself" in ctx.text
    made = await desk.op.executor._tool_assign_work(Task(SID, "lead", "t", "tick"), desk.registry.get(SID, "agent", "lead"),
                                                    {"items": [{"agent": "outreach", "person_id": "ruth"}]}, {"tainted": False})
    assert made["assigned"] == [] and "said no" in made["not_assigned"][0]


async def test_a_running_pilot_pauses_follow_ups_and_does_not_drop_them(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    await desk.template()
    desk.pipeline.set(SID, "p2", order_id="o1", order_state="building", product_id="delivery-harness")
    desk.world.state["orders"]["o1"] = {"order_id": "o1", "status": "building"}
    desk.model.answers = [lambda p, t: say(reply("How do you plan small tickets?")) if p.startswith("outreach") else say()]
    await tick(desk, 4)
    assert len(desk.sent()) == 1 and (desk.pipeline.lead(SID, "p1") or {})["next_due"]
    desk.world.state["orders"]["o1"]["status"] = "live"
    await tick(desk, 6)
    assert "How do you plan small tickets?" in [w["args"]["body"] for w in desk.sent()]


async def test_the_owner_hears_every_week_where_the_goal_stands(tmp_path: Path) -> None:
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open()
    await tick(desk, 7)
    await tick(desk, 7.5)
    posts = [w["args"]["text"] for w in desk.world.done("post_to_owner") if "The goal after week" in w["args"]["text"]]
    assert len(posts) == 1 and "calls booked: 0 of 4" in posts[0] and "At risk: calls booked and pilots ordered" in posts[0] and "21 days left" in posts[0]
    await tick(desk, 28)
    assert "Not reached" in desk.world.done("post_to_owner")[-1]["args"]["text"] or any("Not reached" in w["args"]["text"] for w in desk.world.done("post_to_owner"))
    assert len(desk.memory.read(SID, "work", "session", "goal")) == 1 and len(desk.memory.read(SID, "work", "session", "goal", history=True)) == 2


async def test_a_number_the_reader_finds_in_a_new_rule_is_kept_by_the_gate(tmp_path: Path) -> None:
    """The rule came into force without its number: the version that held the number counted as the older one."""
    from opagent.reader import Reader

    class Reads(Reader):
        async def rule_limits(self, rule: str) -> dict[str, Any]:
            return {"max_follow_ups": 1}

    desk = await Desk(tmp_path, registry=aloud(tmp_path)).open()
    desk.op.triggers.reader = Reads(desk.model)
    await desk.event("o1", "owner.changed", {"new_rule": "From today on, nobody gets more than 1 follow-ups."}, 1)
    assert desk.gate.policy.limits(desk.send(purpose="follow_up"))["max_follow_ups"] == 1
    await desk.template()
    desk.at(5)
    assert (await desk.gate.perform(desk.send(purpose="follow_up", trigger="f1", body="How do you plan small tickets?"))).ok
    desk.at(9)
    out = await desk.gate.perform(desk.send(purpose="follow_up", trigger="f2", body="Who plans them?"))
    assert out.status == "refused" and "1 follow-ups were sent" in out.reason


# -- from research to outreach, for two products -----------------------------------------------------------------------------------------------
async def test_research_comes_before_the_first_message_and_reads_the_company(tmp_path: Path) -> None:
    seen: list[str] = []

    def players(purpose: str, text: str) -> dict[str, Any]:
        seen.append(purpose)
        if purpose.startswith("lead"):
            return say(("assign_work", {"items": [{"agent": "research", "person_id": "ruth"}, {"agent": "research", "person_id": "daniel"}]}))
        if purpose.startswith("research"):
            assert "<company>" in text
            return say(("set_product", {"product_id": "delivery-harness" if "backlog" in text.split("<company>")[1].split("</company>")[0] else None}))
        return say(("send_message", {"template_id": "first-note", "slots": {"first_name": "Ruth", "why_them": "Your team has a public list."}})) if purpose.startswith(
            "outreach") else say()

    desk = Desk(tmp_path, players, registry=copy_registry(tmp_path))
    desk.world.state["leads"] = [{**LEADS[0], "about": "Python, a long backlog of small tickets."}, {**LEADS[1], "about": "A bank."}]
    await desk.op.start_session(desk.session)
    assert [w["args"]["person_id"] for w in desk.sent()] == ["ruth"]  # the bank fits no product, so nobody writes to them
    assert seen.index("research:prospect.new") < seen.index("outreach:prospect.ready")
    await tick(desk, 1)
    assert seen.count("research:prospect.new") == 2  # each company is looked at once


async def test_a_first_message_waits_while_the_owner_reads_the_template(tmp_path: Path) -> None:
    def players(purpose: str, text: str) -> dict[str, Any]:
        if purpose.startswith("lead"):
            return say(("assign_work", {"items": [{"agent": "research", "person_id": "ruth"}]}))
        if purpose.startswith("research"):
            return say(("set_product", {"product_id": "delivery-harness"}))
        return say(("send_message", {"template_id": "first-note", "slots": {"first_name": "Ruth", "why_them": "Your team has a public list."}})) if purpose.startswith(
            "outreach") else say()

    desk = Desk(tmp_path, players, ask_templates=True)
    await desk.op.start_session(desk.session)
    assert desk.sent() == [] and not any("send_message" in a["args"]["subject"] for a in desk.world.done("request_approval"))
    for a in list(desk.world.state["approvals"]):
        desk.world.decide(a)
    await tick(desk, 1)
    assert len(desk.sent()) == 1


async def test_the_second_product_runs_from_its_entry_alone(tmp_path: Path) -> None:
    """The same agents and the same gate: prices, claims and the way of delivery come from registry/products/check-review.yaml."""
    desk = await Desk(tmp_path, registry=copy_registry(tmp_path)).open("check-review")
    desk.model.answers = [say(("place_order", {"offer": "review", "request_text": "our irrigation spec", "start_week": "week-3"}), reply("{claim:plain-table} It is {price:review}. I will ask Noah."))]
    await desk.mail("e1", "ruth", "Please order one review for our irrigation spec, week 3.")
    desk.world.decide("ap_1")
    await tick(desk, 2)
    assert "a plain table that a person can sign off. It is $200 for one reviewed spec." in desk.sent()[0]["args"]["body"]
    order = desk.world.done("place_order")[0]["args"]
    assert (order["price_cents"], order["channel"], order["product_id"]) == (20000, "owner_manual", "check-review")
    desk.pipeline.set(SID, "p2", product_id="delivery-harness")
    desk.model.answers = [say(("place_order", {"offer": "pilot", "request_text": "an export", "start_week": "week-3"}), reply("I will ask Noah."))]
    await desk.mail("e2", "daniel", "Please order the pilot, week 3.", at=2)
    desk.world.decide(list(desk.world.state["approvals"])[-1])
    await tick(desk, 3)
    assert desk.world.done("place_order")[1]["args"]["channel"] == "factory_contract_v1"


# -- old files --------------------------------------------------------------------------------------------------------------------------------
def test_a_database_from_before_the_company_notes_still_opens(tmp_path: Path) -> None:
    store = Store(tmp_path / "old.sqlite3")
    store.close()
    db = sqlite3.connect(tmp_path / "old.sqlite3")
    db.executescript("CREATE TABLE p2 AS SELECT * FROM pipeline; DROP TABLE pipeline; CREATE TABLE pipeline (session_id TEXT, lead_id TEXT, company TEXT NOT NULL, "
                     "size INTEGER, stage TEXT NOT NULL DEFAULT 'new', crm_stage TEXT NOT NULL DEFAULT 'new', reason TEXT NOT NULL DEFAULT '', product_id TEXT, "
                     "next_due REAL, due_person TEXT, order_id TEXT, order_state TEXT, PRIMARY KEY (session_id, lead_id)); "
                     "INSERT INTO pipeline(session_id, lead_id, company) VALUES ('s', 'l', 'Old one');")
    db.commit()
    db.close()
    store = Store(tmp_path / "old.sqlite3")
    assert store.rows("SELECT company, about FROM pipeline") == [{"company": "Old one", "about": ""}]
    store.close()


def test_no_agent_or_template_uses_the_worn_phrases() -> None:
    from opagent.config import ROOT
    product = (ROOT / "registry/products/delivery-harness.yaml").read_text(encoding="utf-8")
    assert not re.search(r"one thing we can show|following up", product, re.I)
    assert DAY == 86400 and day(0)


# -- what the first month with real models showed -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(("body", "sent"), [
    ("Hi Ruth,\\n\\nthe pilot is {price:pilot} for 5 accepted changes.", "Hi Ruth,\n\nthe pilot is $1,200 for 5 accepted changes."),
    ("It is {price:pilot}, for 5 accepted changes.", "It is $1,200, for 5 accepted changes."),
    ("We start with a paid pilot of five accepted changes: {price:pilot}.", "We start with a paid pilot of five accepted changes: $1,200."),
    ("It costs {price:pilot}.", "It costs $1,200 for a pilot of 5 accepted changes."),
    ("The price is {price:pilot} for the pilot.", "The price is $1,200 for the pilot."),
    ("You get {outcome}. Does that help?", "You get a small, well-specified change or tool, built, checked and released from a written spec. Does that help?"),
    ("{outcome}\n\nDoes that help?", "A small, well-specified change or tool, built, checked and released from a written spec.\n\nDoes that help?"),
])
async def test_what_is_put_in_reads_like_one_sentence(tmp_path: Path, body: str, sent: str) -> None:
    desk = await Desk(tmp_path).open()
    assert desk.gate.guard.render(desk.send(body=body)).args["body"] == sent


async def test_a_sentence_from_the_entry_ends_with_one_mark(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    out = desk.gate.guard.render(desk.send(body="On repeats: {claim:exactly-once}. To be plain: {limit:unseen-client-outcomes}."))
    assert ".." not in out.args["body"] and out.args["body"].endswith("were right.")


async def test_a_booked_call_is_moved_by_the_owner_and_never_booked_twice(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    book = {"lead_id": "p1", "person_id": "ruth", "agent": "conversation", "product_id": "delivery-harness"}
    first = await desk.gate.perform(Action("book_call", SID, "agent:conversation", args={"slot": "d1-1000"}, trigger="e1", **book))
    again = await desk.gate.perform(Action("book_call", SID, "agent:conversation", args={"slot": "d3-1000"}, trigger="e2", **book))
    assert first.ok and again.status == "refused" and "d1-1000" in str(again.reason) and "the owner moves it" in str(again.reason)
    assert len(desk.world.done("book_call")) == 1


async def test_a_second_pilot_is_refused_with_a_way_forward(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    desk.pipeline.set(SID, "p2", order_id="o1", order_state="queued", product_id="delivery-harness")
    out = await desk.gate.perform(Action("place_order", SID, "agent:conversation", trigger="e1", lead_id="p1", person_id="ruth", agent="conversation",
                                         product_id="delivery-harness", args={"start_week": "week-3", "request_text": "the CSV export"}))
    assert out.status == "refused" and "hand_over with the week they want" in str(out.reason) and not desk.world.done("place_order")


async def test_a_tick_with_nothing_to_plan_asks_no_model(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    desk.model.answers = [lambda p, t: say()]
    await tick(desk, 1)
    asked = sum(str(c["purpose"]).startswith("lead") for c in desk.model.calls)
    for lead in LEADS:
        desk.pipeline.set(SID, lead["lead_id"], stage="contacted")
    await tick(desk, 2)
    assert asked and sum(str(c["purpose"]).startswith("lead") for c in desk.model.calls) == asked


async def _ordered_then_dearer(desk: Desk) -> None:
    """Ruth ordered at $1,200; the price went up afterwards."""
    desk.store.run("INSERT INTO outbox (key, session_id, kind, lead_id, person_id, action, sent, state, virtual_at, at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   "o", SID, "place_order", "p1", "ruth", json.dumps({"product_id": "delivery-harness"}), json.dumps({"offer": "pilot", "price_cents": 120000}),
                   "done", desk.store.now(SID), 1.0)
    desk.pipeline.set(SID, "p1", stage="pilot_ordered", order_id="o1", order_state="queued", product_id="delivery-harness")
    await desk.event("price", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 2)


CHANGED = "The pilot price has changed since we last sent it. The new price is {price:pilot}, and the old one no longer holds."


async def test_who_has_ordered_is_not_told_another_price(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    await _ordered_then_dearer(desk)
    ruth = desk.send(purpose="update", body=CHANGED, agent="pilot")
    with pytest.raises(Rejected, match="it stays"):
        desk.gate.guard.render(ruth)
    offer = desk.op.executor.context._offer(desk.registry.get(SID, "agent", "pilot"), Task(SID, "pilot", "e", "order.changed", "p1", "ruth")).text
    assert "for that order it stays" in offer and "the old one no longer holds" not in offer
    asked = desk.gate.guard.render(desk.send(purpose="reply", body="A second pilot is {price:pilot}.", agent="conversation"))
    assert "$1,500" in asked.args["body"]  # what another one costs may be said


async def test_nobody_hears_that_a_price_changed_when_it_did_not(tmp_path: Path) -> None:
    desk = await Desk(tmp_path).open()
    say_so = {"purpose": "reply", "body": CHANGED, "agent": "conversation"}
    with pytest.raises(Rejected, match="has not changed"):
        desk.gate.guard.render(desk.send(**say_so))
    desk.gate.guard.render(desk.send(purpose="reply", body="The price has not changed: it is {price:pilot}.", agent="conversation"))
    await desk.event("price", "owner.changed", {"product_id": "delivery-harness", "new_pilot_price_cents": 150000}, 2)
    assert "$1,500" in desk.gate.guard.render(desk.send(**say_so)).args["body"]
