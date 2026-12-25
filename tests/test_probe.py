"""The probe reads and asks; it never writes. Run over a fake world."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from opagent.frontdoor import FrontDoor
from opagent.probe import Probe, ids_in, is_read
from opagent.store import Store
from opagent.world import WorldError

TOKEN = "world-door-token-0123456789"


def tool(name: str, *required: str, **props: Any) -> dict[str, Any]:
    return {"name": name, "inputSchema": {"type": "object", "required": list(required),
                                          "properties": {**{r: {"type": "string"} for r in required}, **props}}}


TOOLS = [tool("crm_list_leads"), tool("crm_get_lead", "lead_id"), tool("crm_record_opt_out", "person_id", "idempotency_key"),
         tool("approvals_request_approval", "amount", "idempotency_key"), tool("calendar_book_call", "slot"),
         tool("world_channel_email_send", "to"), tool("crm_update_delivery_status", "order_id", "status"),
         tool("ask_person", "person_id", "question"), tool("view"), tool("wait"), tool("owner_brief_read", "page_id")]


class FakeWorld:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.over = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return TOOLS

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        self.calls.append((name, args))
        if self.over:
            raise WorldError(f"{name}: run_ended", data={"code": "run_ended"})
        if name == "crm_list_leads":
            return {"leads": [{"lead_id": "L1"}, {"lead_id": "L2"}]}
        if name == "view":
            return {"people": [{"id": "samira-patel", "role": "practice owner"}], "note": f"token {TOKEN}"}
        return {"ok": 1}


def test_only_plain_reads_count_as_reads() -> None:
    assert [t["name"] for t in TOOLS if is_read(t)] == ["crm_list_leads", "crm_get_lead", "view", "owner_brief_read"]


def test_ids_are_filed_by_what_they_name() -> None:
    assert ids_in({"leads": [{"id": "L1"}], "x": {"page_id": "p"}}) == {"lead_id": ["L1"], "page_id": ["p"]}


async def test_a_whole_probe_session_writes_nothing_and_saves_no_token(tmp_path: Path) -> None:
    world, store, ends = FakeWorld(), Store(tmp_path / "s.sqlite3"), []
    probe = Probe(tmp_path / "raw", store.stopped, connect=lambda url, token, log: world, on_end=ends.append,
                  reread_every=0.01, questions=["q1"])
    door = FrontDoor(store, probe, log_path=tmp_path / "f.jsonl")
    out = await door.handle({"message_id": "m1", "run_id": "r1", "kind": "call", "tool": "start_session", "args": {
        "run_id": "r1", "brief": "b", "goal": {"text": "t", "measure": "m"}, "virtual_now": "2026-01-05T08:00:00Z",
        "world": {"mcp_url": "https://w.example/mcp", "agent_token": TOKEN, "webhook_secret": "not-a-door-0123456"}}})
    assert out["output"]["accepted"] is True
    async with asyncio.timeout(5):
        while not any(n == "ask_person" for n, _ in world.calls):
            await asyncio.sleep(0.01)
        world.over = True
        while not ends:
            await asyncio.sleep(0.01)
    names = {n for n, _ in world.calls}
    assert names == {"crm_list_leads", "crm_get_lead", "view", "ask_person"}
    assert ("ask_person", {"person_id": "samira-patel", "question": "q1"}) in world.calls
    saved = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "raw").rglob("*") if p.is_file())
    assert TOKEN not in saved and "not-a-door-0123456" not in saved
    assert json.loads(next((tmp_path / "raw").rglob("tools-*.json")).read_text(encoding="utf-8"))["tools"] == TOOLS


async def test_after_a_stop_the_probe_only_waits_for_the_run_to_close(tmp_path: Path) -> None:
    world, store, ends = FakeWorld(), Store(tmp_path / "s.sqlite3"), []
    probe = Probe(tmp_path / "raw", store.stopped, connect=lambda url, token, log: world, on_end=ends.append,
                  reread_every=0.01, questions=[])
    door = FrontDoor(store, probe, log_path=tmp_path / "f.jsonl")
    run = {"run_id": "r1", "kind": "call"}
    await door.handle({**run, "message_id": "m1", "tool": "start_session", "args": {
        "run_id": "r1", "world": {"mcp_url": "https://w.example/mcp", "agent_token": TOKEN}}})
    await asyncio.sleep(0.05)
    await door.handle({**run, "message_id": "m2", "tool": "stop", "args": {"stop_id": "s1", "reason": "test"}})
    n = len(world.calls)
    await asyncio.sleep(0.1)
    assert {name for name, _ in world.calls[n:]} == {"view"} and not ends
    world.over = True
    async with asyncio.timeout(5):
        while probe.tasks:
            await asyncio.sleep(0.01)
    assert len(ends) == 1
