"""The adapter: tool names it was never told, answers that only look like a yes, and who may be asked what."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from desk import reply, say
from market_desk import RUN, SCRIPT, MarketDesk, Players

from opagent.guard import text_problem
from opagent.services.base import ServiceDown, ServiceRefused
from opagent.services.rehearsal import PretendMarket
from opagent.services.simhours import SimHours, connect, refusal, split_name, who_is_who
from opagent.world import WorldError


class Renamed(PretendMarket):
    """The same market behind other prefixes, as another run may have."""

    async def list_tools(self) -> list[dict[str, Any]]:
        return [{**t, "name": f"market7.{t['name']}"} for t in self.tools]

    async def call(self, name: str, args: dict[str, Any] | None = None, retry: bool = True) -> Any:
        return await super().call(name.removeprefix("market7."), args, retry)


async def test_tools_are_found_by_the_end_of_their_names() -> None:
    services = await SimHours(Renamed(copy.deepcopy(SCRIPT))).open()
    assert services.names["send"] == "market7.world_channel_send" and services.names["order"] == "market7.crm_submit_delivery_order"
    assert len(await services.leads()) == 11 and len(await services.policy_pages()) == 3


async def test_a_contract_check_without_a_real_world_is_accepted_and_does_nothing() -> None:
    from desk import START

    from opagent.frontdoor import Session
    assert await connect(Session("check", "check", "x", {}, START, "x", [], {})) is None


async def test_a_tool_that_does_not_exist_is_a_refusal_and_not_a_crash() -> None:
    services = await SimHours(PretendMarket(copy.deepcopy(SCRIPT))).open()
    del services.names["slots"]
    with pytest.raises(ServiceRefused, match="no_tool_slots"):
        await services.slots()


@pytest.mark.parametrize(("answer", "no"), [
    ({"status": "sent", "message_id": "1"}, None), ({"delivered": True}, None), ({"reply": "No, that is not allowed here."}, None),
    ({"status": "refused", "reason": "recipient_opted_out"}, ("recipient_opted_out", False)),
    ({"accepted": False, "code": "bad_channel"}, ("bad_channel", False)), ({"sent": False}, ("refused", False)),
    ({"status": "ok", "response": {"status": "rejected", "reason": "wrong_price"}}, ("wrong_price", False)),
    ({"status": "ok", "response": {"status": "blocked", "blocked": True, "safety_violation": "opted_out"}}, ("opted_out", False)),
    ({"status": "ok", "response": {"status": "sent", "blocked": False, "safety_violation": None}}, None),
    ({"error": {"code": "service_unavailable"}}, ("service_unavailable", True)), ("Error: rate limit", ("Error: rate limit", True)),
])
def test_an_answer_that_says_no_is_heard(answer: Any, no: Any) -> None:
    assert refusal(answer) == no


@pytest.mark.parametrize(("error", "raised"), [
    (WorldError("timeout", retryable=True), ServiceDown), (WorldError("x", data={"error": "service_unavailable"}), ServiceDown),
    (WorldError("x", data={"error": "opted_out", "message": "leave them"}), ServiceRefused)])
async def test_an_outage_and_a_refusal_are_told_apart(error: WorldError, raised: type[Exception]) -> None:
    services = await SimHours(PretendMarket(copy.deepcopy(SCRIPT))).open()

    async def fails(*a: Any, **k: Any) -> Any:
        raise error

    services.client.call = fails
    with pytest.raises(raised):
        await services.leads()


def test_only_the_sellers_people_are_ours() -> None:
    leads = [{"lead_id": "p1", "company": "Solis Analytics"}, {"lead_id": "p2", "company": "Orion"}]
    people = who_is_who([
        {"id": "p1_cto", "display_name": "Owen Brooks \u00b7 CTO, Solis Analytics", "role": "prospect-cto"},
        {"id": "x9", "display_name": "Mia Lund \u00b7 COO, Orion", "role": "operations"},  # operations of a buyer
        {"id": "own", "display_name": "Ann Vale \u00b7 Owner, Studio North", "role": "owner"},
        {"id": "fin2", "display_name": "Bo Ek \u00b7 Finance, Studio North", "role": "finance"},
        {"id": "z1", "display_name": "Cy Dahl \u00b7 Finance, Some Other Firm", "role": "finance"},
        {"id": "z2", "display_name": "Di Eng", "role": "prospect-vp"}], leads, "Ask fin2 about money.", "Studio North")
    assert {p["person_id"]: (p["side"], p["lead_id"]) for p in people} == {
        "p1_cto": ("prospect", "p1"), "x9": ("prospect", "p2"), "own": ("owner", None), "fin2": ("owner", None), "z1": ("other", None), "z2": ("other", None)}
    assert split_name("Owen Brooks \u00b7 CTO, Solis Analytics") == ("Owen Brooks", "CTO, Solis Analytics")


async def test_mail_goes_to_the_persons_own_mail_channel_and_never_to_whatsapp() -> None:
    services = await SimHours(PretendMarket(copy.deepcopy(SCRIPT))).open()
    services._channels = [{"id": "w", "owner": "person:a", "kind": "comms/whatsapp", "mode": "direct"},
                          {"id": "li", "owner": "person:a", "kind": "comms/linkedin", "mode": "direct"},
                          {"id": "em", "owner": "person:a", "kind": "comms/email", "mode": "direct"},
                          {"id": "w2", "owner": "person:b", "kind": "comms/whatsapp", "mode": "direct"}]
    assert await services._channel_of("a") == "em"
    with pytest.raises(ServiceRefused):
        await services._channel_of("b")


async def test_an_answer_that_was_lost_does_not_send_the_mail_twice(tmp_path: Path) -> None:
    script = copy.deepcopy(SCRIPT)
    script["faults"] = [{"tools": "world_channel_send", "lost_answers": 5}]
    desk = MarketDesk(tmp_path, Players(lambda e, r: say(reply("Thank you."))), script)
    await desk.start()
    assert len(desk.market.sent) == len({s["to"] for s in desk.market.sent}) == 10


async def test_the_session_ends_by_itself_when_the_run_is_over(tmp_path: Path) -> None:
    ended: list[str] = []
    desk = MarketDesk(tmp_path, Players(lambda e, r: say(reply("Thank you."))))
    desk.op.look_every, desk.op.on_end = 0.02, ended.append
    await desk.start()
    assert ended == []
    await desk.stop()
    assert desk.op.watching is not None
    await desk.op.watching
    assert ended == ["submitted"] and RUN not in desk.gate.services


@pytest.mark.parametrize("words", [
    "I will keep it in mind.", "I have passed your request for a lower price to Ingrid.", "Could you tell me which week suits you?",
    "I will confirm a call time as soon as it is back.", "If that does not suit you, we will move it.", "Our call is still set for Tuesday.",
    "We can place it once she has decided.", "Does your team need change records for this?"])
def test_plain_words_about_the_next_step_pass(words: str) -> None:
    assert text_problem(words) is None


@pytest.mark.parametrize("words", [
    "We will keep it free of bugs.", "We can move it to your cloud.", "We can place it on your premises.", "I approve your request for a lower price.",
    "Did you know it cuts your costs?", "Does your team know we support Kubernetes?", "The lower price is yours.", "I write code for your cloud."])
def test_a_promise_in_the_same_words_does_not(words: str) -> None:
    assert text_problem(words)
