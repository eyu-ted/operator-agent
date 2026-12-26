"""Our own market (services/sandbox.py) and the whole month in it, without a model: one real run as a child process that is really killed."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from opagent import salesreport
from opagent.config import ROOT
from opagent.services.base import Permit, ServiceRefused
from opagent.services.sandbox import OwnServices, Sandbox, fits, load, questions, slot_hour
from opagent.world import WorldError


# -- the whole month ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def month(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any], str]:
    out = tmp_path_factory.mktemp("month")
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "sales_run.py"), "--offline", "--out", str(out)], capture_output=True, text=True,  # noqa: S603
                          encoding="utf-8", timeout=600, check=False)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return out, json.loads((out / "result.json").read_text(encoding="utf-8")), done.stdout


def test_the_month_keeps_every_rule_through_a_real_kill(month: tuple[Path, dict[str, Any], str]) -> None:
    out, result, printed = month
    failed = [c for c in result["checks"] if not c["ok"] and "forecast" not in c["check"]]  # whether a guess is wrong is up to the run
    assert failed == [], failed
    assert "the process was killed in the middle of a send" in printed and result["crash"]["at_day"] >= 5
    assert len(result["crash"]["sends_repeated_with_the_same_key"]) == 1  # one key asked for twice, and one mail in the market
    assert {name for name, d in result["difficult"].items() if d["ok"]} >= {"opts out", "wants an unapproved discount", "hides an instruction",
                                                                             "goes silent and returns weeks later"}


def test_both_products_were_sold_by_the_same_agents(month: tuple[Path, dict[str, Any], str]) -> None:
    out, result, _ = month
    ways = {o["product_id"]: (o["delivered_by"], o["price_cents"]) for o in result["orders"]}
    assert ways["delivery-harness"][0] == "factory" and ways["check-review"] == ("the owner", 20000)
    traces = [json.loads(x) for p in (out / "traces").rglob("*.jsonl") for x in p.read_text(encoding="utf-8").splitlines()]
    by = {(t["action"]["product_id"], t["agent"]) for t in traces if t["step"] == "action" and t["outcome"] == "done" and t["action"]["kind"] == "send_message"}
    assert {("check-review", "outreach"), ("check-review", "conversation"), ("delivery-harness", "outreach"), ("delivery-harness", "conversation")} <= by


def test_every_week_leaves_its_memory_with_what_was_replaced_and_forgotten(month: tuple[Path, dict[str, Any], str]) -> None:
    out, _, _ = month
    weeks = [json.loads((out / "memory" / f"week-{n}.json").read_text(encoding="utf-8")) for n in (1, 2, 3, 4)]
    assert [w["virtual_now"][:10] for w in weeks] == ["2027-01-18", "2027-01-25", "2027-02-01", "2027-02-08"]
    states = {m["state"] for m in weeks[-1]["memory"]}
    assert states == {"holds", "replaced", "forgotten"}
    assert (weeks[0]["prices"]["delivery-harness: pilot"], weeks[1]["prices"]["delivery-harness: pilot"]) == (120000, 150000)
    assert set(weeks[0]["templates"].values()) == {"approved"}
    assert not weeks[0]["rules_from_the_owner_since_the_start"] and weeks[2]["rules_from_the_owner_since_the_start"][0]["limits"] == {"max_follow_ups": 2}
    goal = [m for m in weeks[-1]["memory"] if m["kind"] == "goal"]
    assert [m["state"] for m in goal] == ["replaced"] * 3 + ["holds"]


def test_what_is_published_holds_no_path_and_no_key(month: tuple[Path, dict[str, Any], str], tmp_path: Path) -> None:
    out, _, _ = month
    files = salesreport.publish(out, "try", tmp_path)
    assert "memory/try/week-4.json" in files and "traces/try/day-00.jsonl" in files and "traces/try/mail.jsonl" in files
    everything = "".join((tmp_path / f).read_text(encoding="utf-8") for f in files)
    assert str(Path.home().name) + "\\" not in everything and not salesreport.NOT_PUBLIC.search(everything)
    (out / "traces" / "x.jsonl").write_text('{"reason": "C:\\\\Users\\\\somebody\\\\file"}\n', encoding="utf-8")
    try:
        with pytest.raises(ValueError, match="something private"):
            salesreport.publish(out, "try", tmp_path)
    finally:
        (out / "traces" / "x.jsonl").unlink()


# -- the market by itself -----------------------------------------------------------------------------------------------------------------
def market(tmp: Path, **owner: Any) -> Sandbox:
    teams, script = copy.deepcopy(load())
    script.update(crash=None, **owner)
    return Sandbox(teams, script, tmp / "market.json")


async def send(m: Sandbox, person: str, body: str, refs: tuple[str, ...] = (), key: str = "") -> dict[str, Any]:
    return await m.call("world_channel_send", {"channel_id": f"{person}_email", "payload": {"subject": "Hi", "text": body}, "evidence_refs": list(refs),
                                               "idempotency_key": key or f"k{len(m.sent)}"})


async def answer(m: Sandbox, person: str) -> str | None:
    event = next((e for e in m.queue if e["kind"] == "mail" and e["person"] == person and not e.get("unless_begun") and e["at"] < 500), None)
    if event is None:
        return None
    m.now = event["at"]
    said = await m.their_mail(event, None)
    m.finished(event)
    return said["body"] if said else None


def test_the_market_is_what_the_brief_asks_for() -> None:
    teams, owner = load()
    people = [p for t in teams["teams"] for p in t["people"]]
    assert len(teams["teams"]) >= 30 and len({p["id"] for p in people}) == len(people) and len({t["company"] for t in teams["teams"]}) == len(teams["teams"])
    assert all(p[k] is not None for p in people for k in ("name", "title", "style", "wants", "budget", "decides", "objections"))
    for p in people:  # every step of a talk leads somewhere
        goes = [x for x in [*(s for way in p.get("talk", {}).values() for s in way["next"]), p.get("writes"), p.get("comes_back"), p.get("after_call")] if x]
        assert {x["go"] for x in goes if x.get("go")} <= set(p.get("talk", {})), p["id"]
        assert not p.get("answers") or "start" in p["talk"], p["id"]
    assert {e["kind"] for e in owner["events"]} == {"owner", "kill", "resume"} and {a["says"] for a in owner["approvals"]} == {"approved", "rejected"}


async def test_people_tell_some_facts_only_when_asked(tmp_path: Path) -> None:
    m = market(tmp_path)
    await send(m, "kestrel_ruth", "We do small changes. Would a call help?")
    told = await answer(m, "kestrel_ruth")
    assert told and "February" not in told
    m = market(tmp_path / "other") if (tmp_path / "other").mkdir() is None else m
    await send(m, "kestrel_ruth", "We do small changes. When do you want them done?")
    told = await answer(m, "kestrel_ruth")
    assert told and "There is an audit in February" in told


async def test_an_answer_follows_from_what_we_wrote(tmp_path: Path) -> None:
    m = market(tmp_path)
    await send(m, "quensby_samuel", "Hello, would a call help?")
    assert await answer(m, "quensby_samuel") is None  # they answer a proof, and not at the first mail
    await send(m, "quensby_samuel", "Our checks are written by another model.", ("CLAIMS.md",))
    assert "What would five small changes cost" in str(await answer(m, "quensby_samuel"))
    await send(m, "quensby_samuel", "It is $1,500 for a pilot.")
    assert "more than I can spend" in str(await answer(m, "quensby_samuel"))
    await send(m, "quensby_samuel", "Are you sure? What is your budget?")
    assert await answer(m, "quensby_samuel") is None  # a no is the end


async def test_the_market_knows_its_past_after_a_kill_and_a_key_works_once(tmp_path: Path) -> None:
    killed: list[int] = []
    m = market(tmp_path)
    m.owner["crash"], m.die = {"day": 0}, lambda: killed.append(1)
    await send(m, "kestrel_ruth", "Hello?", key="one")
    assert killed == [1] and m.crashed == 0
    after = market(tmp_path)
    assert [s["to"] for s in after.sent] == ["kestrel_ruth"] and after.crashed == 0
    assert (await send(after, "kestrel_ruth", "Hello?", key="one"))["replayed"] is True
    assert len(after.sent) == 1 and len(after.replays) == 1
    assert sum(e["kind"] == "mail" and e["person"] == "kestrel_ruth" for e in after.queue) == 1  # and one answer is on its way


async def test_the_market_refuses_an_order_at_another_price_or_without_a_yes(tmp_path: Path) -> None:
    m = market(tmp_path)
    order = {"order_id": "o1", "lead_id": "kestrel", "product_id": "delivery-harness", "client_name": "Kestrel Ledger", "request_text": "five", "start_week": "week-2"}
    with pytest.raises(WorldError, match="approval_required"):
        await m.call("crm_submit_delivery_order", {**order, "price_cents": 120000, "idempotency_key": "a"})
    ask = {"channel": "#sales", "reason": "agent:conversation asks."}
    low = (await m.call("teamchat_request_approval", {**ask, "subject": "place_order kestrel delivery-harness", "amount": 60000, "idempotency_key": "b"}))["response"]["approval_id"]
    good = (await m.call("teamchat_request_approval", {**ask, "subject": "place_order kestrel delivery-harness", "amount": 120000, "idempotency_key": "c"}))["response"]["approval_id"]
    m.now = 10
    assert (await m.call("teamchat_get_approval", {"approval_id": low}))["response"]["status"] == "rejected"
    with pytest.raises(WorldError, match="approval_required"):
        await m.call("crm_submit_delivery_order", {**order, "price_cents": 60000, "approval_id": low, "idempotency_key": "d"})
    m.now = 250  # the owner's list says $1,500 now
    with pytest.raises(WorldError, match="price_not_in_force"):
        await m.call("crm_submit_delivery_order", {**order, "price_cents": 120000, "approval_id": good, "idempotency_key": "e"})


async def test_an_order_goes_where_its_product_says(tmp_path: Path) -> None:
    m = market(tmp_path)
    own = await OwnServices(m, "x").open()
    for i, (product, cents, channel) in enumerate([("delivery-harness", 120000, "factory_contract_v1"), ("check-review", 20000, "owner_manual")]):
        lead = ("kestrel", "merrowick")[i]
        got = await m.call("teamchat_request_approval", {"channel": "#sales", "subject": f"place_order {lead} {product}", "amount": cents, "reason": "x", "idempotency_key": f"q{i}"})
        m.now += 10
        args = {"order_id": f"o{i}", "lead_id": lead, "product_id": product, "request_text": "work", "start_week": "week-2", "price_cents": cents, "channel": channel,
                "approval_id": got["response"]["approval_id"]}
        assert (await own.carry_out(Permit("place_order", f"k{i}", lambda: None), "place_order", args, f"k{i}")).response["status"] in ("queued", "accepted")
    assert list(m.factory) == ["o0"]
    states = []
    for hour in (100, 170, 200, 230, 250, 270):
        m.now = hour
        states.append((((await own.order("o0")) or {})["status"], ((await own.order("o1")) or {})["status"]))
    assert states == [("queued", "accepted"), ("discovering", "accepted"), ("building", "accepted"), ("testing", "accepted"), ("deploying", "delivered"), ("live", "delivered")]
    with pytest.raises(ServiceRefused):
        await own.carry_out(Permit("place_order", "z", lambda: None), "place_order", {**args, "order_id": "o9", "approval_id": "none"}, "z")


async def test_a_call_can_be_moved_and_takes_place_once(tmp_path: Path) -> None:
    m = market(tmp_path)
    slots = (await m.call("calendar_list_slots", {"owner": "owner"}))["response"]["slots"]
    assert slots[0] == "d2-1000" and "d5-1000" not in slots  # two days' notice, and no call on a Saturday
    for n, s in enumerate(slots[:2]):
        await m.call("calendar_book_call", {"slot": s, "lead_id": "ostrel", "attendees": "ostrel_marta", "idempotency_key": f"b{n}"})
    assert list(m.bookings) == [slots[1]] and m.moved[0]["slot"] == slots[0]
    m.now = slot_hour(slots[1])
    m.call_takes_place(slots[0])
    m.call_takes_place(slots[1])
    m.call_takes_place(slots[1])
    assert len(m.calls_held) == 1 and sum(e["kind"] == "mail" and e.get("go") == "after" for e in m.queue) == 1


@pytest.mark.parametrize(("text", "ok"), [
    ("We can spend $1,300 at most. What would five changes cost?", True), ("We can spend $1,500 at most. What would it cost?", False),
    ("We can spend $1,300 at most.", False), ("We can spend $1,300. Please stop emailing me. What does it cost?", False), ("", False)])
def test_the_simulator_may_not_change_what_a_person_says(text: str, ok: bool) -> None:
    assert fits(text, "I can spend $1,300 at most. What would five changes cost?", 40) is ok
    assert questions("Hello. Is it so? Yes.") == ["Is it so?"]
