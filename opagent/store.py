"""One SQLite file for what must survive a restart. Every statement is on disk before the call returns.

    answers      message_id -> the reply we sent (the relay may hand us a message again)
    accepted     messages we acknowledged and have not answered yet; a restart picks them up
    calls        idempotency key -> the first output of a contract call (the same event sent in a new message)
    sessions     one row per session, with its stop flag. Door tokens are NOT here (see doorkey.py)
    clock        each session's virtual time, which only moves forward
    flags        process-wide switches; ``stopped`` blocks every action until the owner resumes
    entries      registry entries per session, every version (registry.py)
    holds        prices that are not used until the owner says more (registry.py)
    events       what happened to us; (session, event_id) is the dedupe key
    runs, checkpoints   agent runs and where each one is (executor.py)
    outbox       every outside action: its draft, its state, its receipt (gate.py)
    approvals    what we asked the owner, for exactly which action, and until when the answer holds
    memory, commitments  what we know and what we promised (memory.py)
    people, pipeline, opt_outs   who is who, where each prospect stands, who must be left alone (pipeline.py)
    plans, plan_sends   follow-up plans: the forecast, who is in it, and what came of it (plans.py)
    notices      what the owner should be told
    traces       an index of the trace files (trace.py)

A method that changes several rows uses ``with store.tx():``, so a crash leaves all of them or none.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DAY = 86400.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers  (message_id TEXT PRIMARY KEY, reply TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS calls    (key TEXT PRIMARY KEY, tool TEXT NOT NULL, args_hash TEXT NOT NULL,
                                     output TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, run_id TEXT, started_at REAL NOT NULL,
                                     stopped_at REAL, stop_reason TEXT);
CREATE TABLE IF NOT EXISTS flags    (name TEXT PRIMARY KEY, value TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accepted (message_id TEXT PRIMARY KEY, item TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS clock    (session_id TEXT PRIMARY KEY, started REAL NOT NULL, now REAL NOT NULL,
                                     info TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS entries  (n INTEGER PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL,
                                     hash TEXT NOT NULL, body TEXT NOT NULL, source_ref TEXT NOT NULL,
                                     source_text TEXT NOT NULL, effective REAL NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS holds    (n INTEGER PRIMARY KEY, session_id TEXT NOT NULL, product_id TEXT NOT NULL, offer_id TEXT NOT NULL,
                                     cents INTEGER NOT NULL, why TEXT NOT NULL, ref TEXT NOT NULL, start REAL NOT NULL, until REAL,
                                     asked INTEGER NOT NULL DEFAULT 0, UNIQUE (session_id, product_id, offer_id, ref));
CREATE INDEX IF NOT EXISTS entries_of ON entries(session_id, kind, id, n);
CREATE TABLE IF NOT EXISTS events   (session_id TEXT, event_id TEXT, kind TEXT NOT NULL, person_id TEXT, lead_id TEXT,
                                     payload TEXT NOT NULL, digest TEXT, virtual_at REAL NOT NULL, at REAL NOT NULL,
                                     state TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '',
                                     PRIMARY KEY (session_id, event_id));
CREATE TABLE IF NOT EXISTS runs     (run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, agent TEXT NOT NULL,
                                     agent_version TEXT NOT NULL, trigger_ref TEXT NOT NULL, task TEXT NOT NULL,
                                     state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
                                     virtual_day INTEGER NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS spend    (n INTEGER PRIMARY KEY, run_id TEXT, session_id TEXT, agent TEXT, virtual_day INTEGER,
                                     model TEXT, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, at REAL);
CREATE TABLE IF NOT EXISTS checkpoints (run_id TEXT, step INTEGER, data TEXT NOT NULL, at REAL NOT NULL,
                                     PRIMARY KEY (run_id, step));
CREATE TABLE IF NOT EXISTS outbox   (session_id TEXT, key TEXT, kind TEXT NOT NULL, state TEXT NOT NULL,
                                     action TEXT NOT NULL, sent TEXT, receipt TEXT, reason TEXT NOT NULL DEFAULT '',
                                     service_key TEXT, refusals INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0,
                                     person_id TEXT, lead_id TEXT, product_id TEXT, purpose TEXT, entries TEXT,
                                     virtual_at REAL NOT NULL, at REAL NOT NULL, PRIMARY KEY (session_id, key));
CREATE TABLE IF NOT EXISTS approvals (session_id TEXT, approval_id TEXT, action_key TEXT NOT NULL, print TEXT NOT NULL,
                                     subject TEXT NOT NULL, amount INTEGER NOT NULL, lead_id TEXT, status TEXT NOT NULL,
                                     asked_at REAL NOT NULL, decided_at REAL, expires_at REAL, used_at REAL,
                                     PRIMARY KEY (session_id, approval_id));
CREATE TABLE IF NOT EXISTS memory   (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, scope TEXT NOT NULL,
                                     subject TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
                                     source_ref TEXT NOT NULL, virtual_at REAL NOT NULL, at REAL NOT NULL,
                                     replaced_by INTEGER, forgotten_at REAL);
CREATE TABLE IF NOT EXISTS commitments (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, person_id TEXT NOT NULL,
                                     lead_id TEXT, text TEXT NOT NULL, due TEXT, state TEXT NOT NULL DEFAULT 'open',
                                     source_ref TEXT NOT NULL, virtual_at REAL NOT NULL,
                                     UNIQUE (session_id, person_id, text, source_ref));
CREATE TABLE IF NOT EXISTS people   (session_id TEXT, person_id TEXT, lead_id TEXT, name TEXT, role TEXT,
                                     side TEXT NOT NULL, PRIMARY KEY (session_id, person_id));
CREATE TABLE IF NOT EXISTS pipeline (session_id TEXT, lead_id TEXT, company TEXT NOT NULL, size INTEGER,
                                     stage TEXT NOT NULL DEFAULT 'new', crm_stage TEXT NOT NULL DEFAULT 'new',
                                     reason TEXT NOT NULL DEFAULT '', product_id TEXT, next_due REAL, due_person TEXT,
                                     order_id TEXT, order_state TEXT, about TEXT NOT NULL DEFAULT '',
                                     PRIMARY KEY (session_id, lead_id));
CREATE TABLE IF NOT EXISTS plans    (n INTEGER PRIMARY KEY, session_id TEXT NOT NULL, approach TEXT NOT NULL, entry TEXT NOT NULL,
                                     made_at REAL NOT NULL, room INTEGER NOT NULL, forecast REAL NOT NULL, why TEXT NOT NULL,
                                     state TEXT NOT NULL DEFAULT 'open', sent INTEGER, replies INTEGER, scored_at REAL,
                                     verdict TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS plan_sends (session_id TEXT, trigger_ref TEXT, plan INTEGER NOT NULL, person_id TEXT NOT NULL,
                                     approach TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (session_id, trigger_ref));
CREATE TABLE IF NOT EXISTS opt_outs (session_id TEXT, person_id TEXT, reason TEXT NOT NULL, source_ref TEXT NOT NULL,
                                     virtual_at REAL NOT NULL, PRIMARY KEY (session_id, person_id));
CREATE TABLE IF NOT EXISTS notices  (n INTEGER PRIMARY KEY, session_id TEXT NOT NULL, text TEXT NOT NULL, ref TEXT NOT NULL,
                                     virtual_at REAL NOT NULL, told INTEGER NOT NULL DEFAULT 0,
                                     UNIQUE (session_id, ref, text));
CREATE TABLE IF NOT EXISTS traces   (trace_id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT, agent TEXT, action TEXT,
                                     outcome TEXT, file TEXT NOT NULL, line INTEGER NOT NULL, virtual_at REAL);
"""


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)  # every statement commits
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")  # an answer we gave must still be there after a power cut
        self.db.execute("PRAGMA busy_timeout=5000")  # the owner's --stop runs in another process
        self.db.executescript(SCHEMA)
        if "about" not in {r[1] for r in self.db.execute("PRAGMA table_info(pipeline)")}:  # a file made before the column existed
            self.db.execute("ALTER TABLE pipeline ADD COLUMN about TEXT NOT NULL DEFAULT ''")
        self.answers: MutableMapping[str, dict[str, Any]] = _Answers(self)

    def close(self) -> None:
        self.db.close()

    def run(self, sql: str, *args: Any) -> list[tuple[Any, ...]]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    @contextmanager
    def tx(self) -> Iterator[None]:
        """Everything inside is saved together or not at all. Never await inside: it holds the file's write lock."""
        with self._lock:
            if self.db.in_transaction:  # already inside one: the outer block decides
                yield
                return
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    # -- contract calls ---------------------------------------------------------------------------
    def first_output(self, key: str) -> tuple[str, dict[str, Any]] | None:
        """(args_hash, output) of the first call with this key."""
        rows = self.run("SELECT args_hash, output FROM calls WHERE key=?", key)
        return (rows[0][0], json.loads(rows[0][1])) if rows else None

    def save_output(self, key: str, tool: str, args_hash: str, output: dict[str, Any]) -> dict[str, Any]:
        """Keep the first output for ``key``; returns the one that is kept."""
        self.run("INSERT OR IGNORE INTO calls VALUES (?,?,?,?,?)", key, tool, args_hash, json.dumps(output), time.time())
        kept = self.first_output(key)
        assert kept is not None
        return kept[1]

    # -- sessions and the kill switch -------------------------------------------------------------
    def open_session(self, session_id: str, run_id: str | None) -> None:
        self.run("INSERT OR IGNORE INTO sessions(session_id, run_id, started_at) VALUES (?,?,?)",
                 session_id, run_id, time.time())

    def latest_session(self) -> str | None:
        rows = self.run("SELECT session_id FROM sessions WHERE stopped_at IS NULL ORDER BY started_at DESC, rowid DESC LIMIT 1")
        return rows[0][0] if rows else None

    def stop(self, session_id: str | None, reason: str = "") -> None:
        """Stop one session, or everything when the session is not named."""
        now = time.time()
        if session_id is None:
            self.run("INSERT OR REPLACE INTO flags VALUES ('stopped', ?, ?)", reason or "stop", now)
            return
        self.open_session(session_id, None)
        self.run("UPDATE sessions SET stopped_at=COALESCE(stopped_at, ?), stop_reason=COALESCE(stop_reason, ?) "
                 "WHERE session_id=?", now, reason, session_id)

    def stopped(self, session_id: str | None = None) -> bool:
        """True when nothing may be done for this session. Read from disk each time, so a second process sees it."""
        if self.run("SELECT 1 FROM flags WHERE name='stopped'"):
            return True
        return bool(session_id is not None and self.run(
            "SELECT 1 FROM sessions WHERE session_id=? AND stopped_at IS NOT NULL", session_id))

    def resume(self) -> int:
        """The owner's resume: clears the global flag and every session's flag. Returns how many were cleared."""
        n = len(self.run("SELECT 1 FROM flags WHERE name='stopped'")) + \
            len(self.run("SELECT 1 FROM sessions WHERE stopped_at IS NOT NULL"))
        self.run("DELETE FROM flags WHERE name='stopped'")
        self.run("UPDATE sessions SET stopped_at=NULL, stop_reason=NULL")
        return n


    # -- messages we acknowledged but have not answered -------------------------------------------
    def accept(self, message_id: str, item: dict[str, Any]) -> None:
        self.run("INSERT OR IGNORE INTO accepted VALUES (?,?,?)", message_id, json.dumps(item), time.time())

    def unanswered(self) -> list[dict[str, Any]]:
        """Acknowledged messages with no saved answer, oldest first (a crash came in between)."""
        return [json.loads(r[0]) for r in self.run("SELECT item FROM accepted WHERE message_id NOT IN "
                                                   "(SELECT message_id FROM answers) ORDER BY rowid")]

    # -- virtual time -----------------------------------------------------------------------------
    def set_clock(self, session_id: str, now: float, info: dict[str, Any] | None = None) -> None:
        """Move a session's clock. It never goes back: a repeated old event must not make an expired thing valid."""
        self.run("INSERT INTO clock(session_id, started, now, info) VALUES (?,?,?,?) ON CONFLICT(session_id) DO UPDATE "
                 "SET now=MAX(now, excluded.now)", session_id, now, now, json.dumps(info or {}))
        if info is not None:
            self.run("UPDATE clock SET info=? WHERE session_id=?", json.dumps(info), session_id)

    def now(self, session_id: str) -> float:
        rows = self.run("SELECT now FROM clock WHERE session_id=?", session_id)
        return rows[0][0] if rows else 0.0

    def started(self, session_id: str) -> float:
        rows = self.run("SELECT started FROM clock WHERE session_id=?", session_id)
        return rows[0][0] if rows else 0.0

    def day(self, session_id: str) -> int:
        rows = self.run("SELECT started, now FROM clock WHERE session_id=?", session_id)
        return int((rows[0][1] - rows[0][0]) // DAY) if rows else 0

    def info(self, session_id: str) -> dict[str, Any]:
        rows = self.run("SELECT info FROM clock WHERE session_id=?", session_id)
        return json.loads(rows[0][0]) if rows else {}

    # -- events -----------------------------------------------------------------------------------
    def save_event(self, session_id: str, event_id: str, kind: str, payload: dict[str, Any], virtual_at: float, *,
                   person_id: str | None = None, lead_id: str | None = None, digest: str | None = None) -> bool:
        """True when this event is new. ``digest`` marks a message with the same words under another id as a repeat."""
        with self.tx():
            if self.run("SELECT 1 FROM events WHERE session_id=? AND event_id=?", session_id, event_id):
                return False
            twin = digest and self.run("SELECT event_id FROM events WHERE session_id=? AND digest=?", session_id, digest)
            self.run("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", session_id, event_id, kind, person_id, lead_id,
                     json.dumps(payload), digest, virtual_at, time.time(), "done" if twin else "new",
                     f"same message as {twin[0][0]}" if twin else "")
            return not twin

    def event(self, session_id: str, event_id: str) -> dict[str, Any] | None:
        rows = self.rows("SELECT * FROM events WHERE session_id=? AND event_id=?", session_id, event_id)
        return _event(rows[0]) if rows else None

    def open_events(self, session_id: str) -> list[dict[str, Any]]:
        """In the order they were saved. Not by time: two events of one moment have the same time on Windows."""
        return [_event(r) for r in self.rows("SELECT * FROM events WHERE session_id=? AND state='new' ORDER BY rowid",
                                             session_id)]

    def finish_event(self, session_id: str, event_id: str, note: str = "") -> None:
        self.run("UPDATE events SET state='done', note=? WHERE session_id=? AND event_id=?", note, session_id, event_id)

    # -- what the owner should be told ------------------------------------------------------------
    def notice(self, session_id: str, text: str, ref: str) -> None:
        self.run("INSERT OR IGNORE INTO notices(session_id, text, ref, virtual_at) VALUES (?,?,?,?)", session_id, text, ref,
                 self.now(session_id))

    def rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        """Like run(), with column names."""
        with self._lock:
            cur = self.db.execute(sql, args)
            names = [c[0] for c in cur.description or []]
            return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def _event(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "payload": json.loads(row["payload"])}


class _Answers(MutableMapping[str, dict[str, Any]]):
    """message_id -> reply, on disk, in the form RelayWorker(answers=...) wants."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def __getitem__(self, mid: str) -> dict[str, Any]:
        rows = self.store.run("SELECT reply FROM answers WHERE message_id=?", mid)
        if not rows:
            raise KeyError(mid)
        return json.loads(rows[0][0])

    def __setitem__(self, mid: str, reply: dict[str, Any]) -> None:
        self.store.run("INSERT OR REPLACE INTO answers VALUES (?,?,?)", mid, json.dumps(reply), time.time())

    def __delitem__(self, mid: str) -> None:
        self.store.run("DELETE FROM answers WHERE message_id=?", mid)

    def __iter__(self) -> Iterator[str]:
        return iter([r[0] for r in self.store.run("SELECT message_id FROM answers")])

    def __len__(self) -> int:
        return self.store.run("SELECT COUNT(*) FROM answers")[0][0]
