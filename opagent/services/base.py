"""What the agents need from the outside world, whoever provides it: our own test market, or Sim Hours.

Reading is open to everybody. There is exactly one way to write, ``carry_out``, and it asks for a Permit. Only the gate makes
permits (tests/test_gate_phase2.py reads the source of every module to prove it), so every write has passed every check.

An adapter fills in the ``_`` methods. Each write carries an idempotency key; ``find`` tells whether a key was used.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class ServiceDown(Exception):
    """No clear answer: the write may or may not have happened. Try again with the same key."""


class ServiceRefused(Exception):
    """The service said no, and nothing happened. ``code`` is its word for why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Receipt:
    """What the service answered. ``replayed``: the key was used before and nothing new happened."""

    response: dict[str, Any] = field(default_factory=dict)
    replayed: bool = False


@dataclass
class Permit:
    """The gate's yes to one action, good for one call. ``still_ok`` looks again at the kill switch and the opt-outs."""

    kind: str
    key: str
    still_ok: Callable[[], str | None]
    used: bool = False


class NotPermitted(RuntimeError):
    pass


class Services(ABC):
    can_look_up = True  # False: find() cannot be used; the gate then repeats the write with the same key

    # -- the one way to write -----------------------------------------------------------------------
    async def carry_out(self, permit: Permit, kind: str, args: dict[str, Any], key: str) -> Receipt:
        """Kinds are those of policy.KINDS. ``args`` holds lead_id, person_id and product_id next to the action's own."""
        if not isinstance(permit, Permit) or permit.used or (permit.kind, permit.key) != (kind, key):
            raise NotPermitted(f"{kind} without a permit of the gate")
        permit.used = True
        late = permit.still_ok()
        if late:
            raise NotPermitted(late)
        return await self._write(kind, args, key)

    @abstractmethod
    async def _write(self, kind: str, args: dict[str, Any], key: str) -> Receipt:
        """One call. No retry inside: the gate retries, because it must look at the kill switch before every try."""

    # -- reading ------------------------------------------------------------------------------------
    @abstractmethod
    async def find(self, kind: str, key: str, args: dict[str, Any]) -> Receipt | None:
        """The receipt of an earlier write with this key, or None when there was none. Raises ServiceDown if unsure."""

    @abstractmethod
    async def leads(self) -> list[dict[str, Any]]:
        """[{lead_id, company, size, stage, about (optional: what the CRM notes on the company)}]"""

    @abstractmethod
    async def people(self) -> list[dict[str, Any]]:
        """[{person_id, lead_id or None, name, role, side: prospect | owner | other}]. "other": we do not know whose side
        they are on, so nobody writes to them."""

    @abstractmethod
    async def policy_pages(self) -> list[dict[str, Any]]:
        """[{id, title, text, updated}]"""

    @abstractmethod
    async def slots(self) -> list[str]: ...

    @abstractmethod
    async def order(self, order_id: str) -> dict[str, Any] | None:
        """{order_id, status, ...}"""

    @abstractmethod
    async def approval(self, approval_id: str) -> dict[str, Any] | None:
        """{approval_id, status: pending | approved | rejected, amount, subject, expires_at (seconds), note, edited (the owner's own words
        for a message: subject, body)}. The last three are optional."""

    @abstractmethod
    async def last_mail_from(self, person_id: str) -> float | None:
        """When this person last wrote, by the mailbox itself (virtual seconds); None when never or not known. A second
        source next to our own records: a reply we failed to save must still stop a follow-up."""

    async def inbox(self) -> list[dict[str, Any]]:
        """Mails the mailbox holds, also those no event told us about: [{event_id, person_id, subject, body, at}]"""
        return []

    async def public_channel(self) -> str | None:
        """The owner's own public channel, or None when there is none."""
        return None

    async def run_state(self) -> dict[str, Any]:
        """{ended: bool, why, left_s: virtual seconds until the end, or None when not known, closing: it says that its last part began}"""
        return {"ended": False, "why": "", "left_s": None}

    async def close(self) -> None:
        return None
