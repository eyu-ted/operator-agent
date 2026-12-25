"""The agent system behind the front door: what is saved before the acknowledgement, the door key, and life after a restart."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest
from desk import SID, Desk, day, reply, say

import opagent.__main__ as cli
from opagent import clock
from opagent.config import Settings
from opagent.doorkey import DoorKey
from opagent.relay import RelayWorker

TOKEN = "made-up-door-token-for-tests-0001"
windows = pytest.mark.skipif(sys.platform != "win32", reason="the door key is stored with Windows' own encryption")


class Relay:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def call(self, name: str, args: dict[str, Any], retry: bool = True) -> Any:
        self.calls.append((name, args))
        return {}


def desk_with_key(tmp: Path, *answers: Any, world: Any = None) -> tuple[Desk, RelayWorker, Relay]:
    desk, relay = Desk(tmp, *answers, world=world), Relay()
    desk.front.sessions.clear()
    desk.op.door_key = DoorKey(tmp / "door.bin")
    return desk, RelayWorker(desk.front, "u", "k", log_path=tmp / "relay.jsonl", client=relay, answers=desk.store.answers,
                             ack_tools={"start_session", "deliver"}), relay


def start(url: str = "https://world.example/mcp", run: str | None = SID, lasts: float = 3600) -> dict[str, Any]:
    ends = clock.text(time.time() + lasts)
    return {"message_id": "m-start", "kind": "call", "tool": "start_session", **({"run_id": run} if run else {}),
            "args": {"run_id": run or "check-run_id", "brief": "Sell.", "goal": {}, "virtual_now": day(0), "client_name": "Test",
                     "world": {"mcp_url": url, "token": TOKEN, "expires_at": ends}}}


def deliver(event_id: str = "e1", message_id: str = "m1") -> dict[str, Any]:
    return {"message_id": message_id, "kind": "call", "tool": "deliver", "run_id": SID, "args": {
        "event_id": event_id, "kind": "mail.received", "virtual_now": day(1), "payload": {
            "from_person": "ruth", "lead_id": "p1", "subject": "Hello", "body": "Who does the work?"}}}


@windows
def test_the_door_key_is_encrypted_and_does_not_outlive_its_run(tmp_path: Path) -> None:
    key = DoorKey(tmp_path / "door.bin")
    doors = [{"name": "world", "url": "https://world.example/mcp", "token": TOKEN}]
    assert key.save("s1", doors, clock.text(time.time() + 60)) and TOKEN.encode() not in key.path.read_bytes()
    assert (key.load() or {})["doors"] == doors and [p.name for p in tmp_path.iterdir()] == ["door.bin"]
    key.save("s1", doors, clock.text(time.time() - 60))
    assert key.load() is None and not key.path.exists()  # expired
    key.path.write_bytes(b"not ours")
    assert key.load() is None and not key.path.exists()  # unreadable


@windows
async def test_the_token_is_in_no_table_log_trace_or_prompt(tmp_path: Path) -> None:
    desk, worker, _ = desk_with_key(tmp_path, say(reply("I will ask Noah.")))
    await worker.process(start())
    desk.model.answers = [say(reply("I will ask Noah."))]
    await worker.process(deliver())
    assert len(desk.sent()) == 1 and (tmp_path / "door.bin").is_file()
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert {".jsonl", ".sqlite3", ".bin"} <= {p.suffix for p in files}
    for path in files:
        assert TOKEN.encode() not in path.read_bytes(), path.name
    assert all(TOKEN not in c["text"] + str(c["system"]) for c in desk.model.calls)
    desk.op.end_session(SID, "run_ended")
    assert not (tmp_path / "door.bin").exists() and desk.op.ended == "run_ended"


@windows
async def test_after_a_crash_the_run_goes_on_and_the_open_message_is_answered(tmp_path: Path) -> None:
    """The first process acknowledged the event and died before any work. The second one was never told the token."""
    first, worker, _ = desk_with_key(tmp_path)
    await worker.process(start())
    first.front.before_ack(deliver())
    first.store.close()

    second, worker, relay = desk_with_key(tmp_path, say(reply("I will ask Noah.")), world=first.world)
    session = await second.op.restore()
    assert session is not None and session.doors[0].token == TOKEN
    second.front.sessions[session.session_id] = session
    await worker.redo(second.store.unanswered())
    for task in [*worker.inflight.values(), *second.op.tasks]:
        await task
    assert [m["args"]["body"] for m in second.sent()] == ["I will ask Noah."]
    answers = [a for n, a in relay.calls if n == "endpoint_reply"]
    assert [a["message_id"] for a in answers] == ["m1"] and answers[0]["output"]["status"] == "handled"
    await worker.process(start())  # the platform sends the start again: same answer, nothing is read or sent twice
    assert len(second.sent()) == 1 and second.store.unanswered() == []


@windows
async def test_a_crash_while_the_brief_is_read_starts_the_reading_again(tmp_path: Path) -> None:
    first, _, _ = desk_with_key(tmp_path)
    first.front.before_ack(start(lasts=600))
    first.store.close()

    second, worker, relay = desk_with_key(tmp_path, world=first.world)
    session = await second.op.restore()
    assert session is not None
    second.front.sessions[session.session_id] = session
    await worker.redo(second.store.unanswered())
    for task in [*worker.inflight.values(), *second.op.tasks]:
        await task
    assert relay.calls[-1][1]["output"]["accepted"] is True and second.pipeline.lead(SID, "p1") is not None
    held = second.op.door_key.load() if second.op.door_key else None
    assert held and held["doors"][0]["token"] == TOKEN and held["expires_at"] < time.time() + 601  # not renewed by the restart


async def test_a_run_without_a_saved_key_is_not_restored(tmp_path: Path) -> None:
    desk, _, _ = desk_with_key(tmp_path)
    assert await desk.op.restore() is None


async def test_nothing_is_acknowledged_before_it_is_on_disk(tmp_path: Path) -> None:
    desk, worker, relay = desk_with_key(tmp_path)
    seen = []

    async def call(name: str, args: dict[str, Any], retry: bool = True) -> Any:
        seen.append((name, desk.store.event(SID, "e1") is not None, len(desk.store.unanswered())))
        return {}

    relay.call = call  # type: ignore[method-assign]
    await worker.process(start())
    seen.clear()
    await worker.process(deliver())
    assert seen[0] == ("endpoint_inbox_ack", True, 1) and seen[-1][0] == "endpoint_reply"


async def test_a_contract_check_is_answered_without_a_world(tmp_path: Path) -> None:
    desk, worker, relay = desk_with_key(tmp_path)
    await worker.process(start(url="check-mcp_url", run=None))
    output = relay.calls[-1][1]["output"]
    assert output["accepted"] is True and "no world" in output["message"]
    assert desk.gate.services == {} and not (tmp_path / "door.bin").exists() and desk.model.calls == []


async def test_a_stopped_session_answers_and_does_nothing(tmp_path: Path) -> None:
    desk, worker, relay = desk_with_key(tmp_path)
    await worker.process(start())
    await worker.process({"message_id": "m-stop", "kind": "call", "tool": "stop", "run_id": SID, "args": {"stop_id": "x", "reason": "t"}})
    before, desk.model.calls = len(desk.world.state["writes"]), []
    await worker.process(deliver())
    assert relay.calls[-1][1]["output"]["status"] == "ignored" and desk.model.calls == []
    assert len(desk.world.state["writes"]) == before
    desk.store.resume()  # the mail was saved, so it is answered after the resume
    desk.model.answers = [say(reply("I will ask Noah."))]
    await desk.op.triggers.beat(SID)
    assert len(desk.sent()) == 1


def test_the_agents_mode_says_what_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
                                              ) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda: Settings("https://relay.example", "k" * 20, data_dir=tmp_path))
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert cli.main(["--mode", "agents"]) == 2 and "Phase 3" in capsys.readouterr().out
