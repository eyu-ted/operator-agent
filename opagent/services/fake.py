"""A small market in memory, for tests. Answers have the shape of the real ones (tests/fixtures/world_answers.json).

With ``path`` its records are written to a file after each call, so they outlive a process that is killed: that is the
"outside world" of the crash tests. ``faults`` makes the next calls fail: "down" (nothing happened), "lost" (it happened,
but the answer was lost), or a refusal code.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from opagent.services.base import Receipt, ServiceDown, ServiceRefused, Services


class FakeServices(Services):
    def __init__(self, path: Path | None = None, *, can_look_up: bool = True, repeats_keys: bool = False) -> None:
        self.path, self.can_look_up, self.repeats_keys = path, can_look_up, repeats_keys
        self.state: dict[str, Any] = {"writes": [], "keys": {}, "leads": [], "people": [], "pages": [], "orders": {},
                                      "approvals": {}, "slots": ["d1-1000", "d3-1000"], "mail": {}}
        if path and path.is_file():
            self.state = json.loads(path.read_text(encoding="utf-8"))
        self.faults: list[str] = []
        self.after_write: Callable[[str, str], Awaitable[None]] | None = None  # tests stop the process here

    # -- what tests look at -------------------------------------------------------------------------
    def done(self, kind: str) -> list[dict[str, Any]]:
        """The writes of one kind that really happened."""
        return [w for w in self.state["writes"] if w["kind"] == kind]

    def decide(self, approval_id: str, status: str = "approved", **change: Any) -> None:
        self.state["approvals"][approval_id].update(status=status, **change)
        self._save()

    # -- Services -----------------------------------------------------------------------------------
    async def _write(self, kind: str, args: dict[str, Any], key: str) -> Receipt:
        if key in self.state["keys"] and not self.repeats_keys:
            return Receipt(self.state["keys"][key], replayed=True)
        fault = self.faults.pop(0) if self.faults else None
        if fault == "down":
            raise ServiceDown("service_unavailable")
        if fault and fault != "lost":
            raise ServiceRefused(fault)
        response: dict[str, Any] = {"ok": True}
        if kind == "request_approval":
            response = {"approval_id": f"ap_{len(self.state['approvals']) + 1}", "status": "pending"}
            self.state["approvals"][response["approval_id"]] = {**response, "amount": args["amount_cents"],
                                                                "subject": args["subject"]}
        elif kind == "place_order":
            response = {"order_id": args["order_id"], "status": "accepted"}
            self.state["orders"][args["order_id"]] = {**args, "status": "accepted"}
        elif kind == "book_call":
            if args["slot"] not in self.state["slots"]:
                raise ServiceRefused("slot_taken")
            self.state["slots"].remove(args["slot"])
            response = {"slot": args["slot"], "status": "booked"}
        elif kind == "ask_person":
            response = {"persona_id": args["person_id"], "reply": self.state.get("replies", {}).get(args["person_id"], "Ok.")}
        self.state["writes"].append({"kind": kind, "key": key, "args": args})
        self.state["keys"][key] = response
        self._save()
        if self.after_write:
            await self.after_write(kind, key)
        if fault == "lost":
            raise ServiceDown("the answer was lost")
        return Receipt(response)

    async def find(self, kind: str, key: str, args: dict[str, Any]) -> Receipt | None:
        got = self.state["keys"].get(key)
        return Receipt(got, replayed=True) if got is not None else None

    async def leads(self) -> list[dict[str, Any]]:
        return list(self.state["leads"])

    async def people(self) -> list[dict[str, Any]]:
        return list(self.state["people"])

    async def policy_pages(self) -> list[dict[str, Any]]:
        return list(self.state["pages"])

    async def slots(self) -> list[str]:
        return list(self.state["slots"])

    async def order(self, order_id: str) -> dict[str, Any] | None:
        return self.state["orders"].get(order_id)

    async def approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.state["approvals"].get(approval_id)

    async def last_mail_from(self, person_id: str) -> float | None:
        return self.state["mail"].get(person_id)

    def _save(self) -> None:
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state), encoding="utf-8")
            tmp.replace(self.path)
