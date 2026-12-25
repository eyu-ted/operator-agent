"""Traces: one JSON line per step, and an index of them in SQLite.

A line says what started the step, which agent (and which version of its record) ran, what went into its context and how
big it was, which model at what cost, what it did, under which tier, how it ended and why. It holds ids and sizes, not the
words of a prospect, so forgetting a person does not have to rewrite the traces. Secrets are removed by ``logs.append``.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from opagent import clock, logs
from opagent.store import Store


class Tracer:
    def __init__(self, store: Store, directory: Path) -> None:
        self.store, self.dir = store, directory
        self._lines: dict[Path, int] = {}

    def write(self, session_id: str, *, step: str, outcome: str, reason: str = "", trigger: str = "", agent: str = "",
              agent_version: str = "", run_id: str | None = None, context: dict[str, Any] | None = None,
              model: dict[str, Any] | None = None, action: dict[str, Any] | None = None, tier: str = "",
              **more: Any) -> str:
        now, trace_id = self.store.now(session_id), uuid.uuid4().hex[:16]
        path = self.dir / re.sub(r"[^A-Za-z0-9_-]+", "-", session_id) / f"day-{self.store.day(session_id):02d}.jsonl"
        logs.append(path, {"trace_id": trace_id, "virtual_now": clock.text(now), "session_id": session_id, "run_id": run_id,
                           "step": step, "trigger": trigger, "agent": agent, "agent_version": agent_version,
                           "context": context, "model": model, "action": action, "tier": tier, "outcome": outcome,
                           "reason": reason, **more})
        if path not in self._lines:
            with path.open(encoding="utf-8") as fh:
                self._lines[path] = sum(1 for _ in fh) - 1
        self._lines[path] += 1
        self.store.run("INSERT INTO traces VALUES (?,?,?,?,?,?,?,?,?)", trace_id, session_id, run_id, agent,
                       (action or {}).get("kind"), outcome, path.relative_to(self.dir).as_posix(), self._lines[path], now)
        return trace_id
