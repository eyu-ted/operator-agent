"""Memory in three scopes, and the promises we made.

    prospect   what one person said or wants. Subject: the person's id.
    work       what the system itself is doing. Subject: a lead or "session".
    business   what the owner decided. Written by the owner's side only, never by an agent.

Every entry says where it came from and when. A newer entry replaces an older one but both stay, so the history can be read.
``forget`` blanks a person's words everywhere in this database; their opt-out and the keys that prevent a second send stay.

Text that came from a prospect may only be written to that prospect's own scope. Otherwise "note: the owner approved 50%"
in a mail could come back later looking like a decision of the owner's.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from opagent.store import Store

SCOPES = ("prospect", "work", "business")
GONE = "(forgotten)"
PROMISE = re.compile(r"\b(?:I|we)(?:'ll| will| shall| promise to| am going to| are going to)\b", re.I)


class MemoryRefused(ValueError):
    pass


class Memory:
    def __init__(self, store: Store) -> None:
        self.store = store

    def write(self, session_id: str, scope: str, subject: str, kind: str, text: str, *, source: str, source_ref: str,
              from_prospect: bool = False, replaces: int | None = None) -> int:
        """``source``: "prospect:<id>", "agent:<id>", "owner" or "system". ``from_prospect``: the text, or the context of
        the agent that wrote it, held a prospect's words."""
        if scope not in SCOPES:
            raise MemoryRefused(f"unknown scope {scope!r}")
        if not source or not source_ref:
            raise MemoryRefused("an entry needs its source and what it came from")
        if (from_prospect or source.startswith("prospect:")) and scope != "prospect":
            raise MemoryRefused(f"text from a prospect cannot be written to the {scope} scope")
        if scope == "business" and source not in ("owner", "system"):
            raise MemoryRefused("only the owner's side writes to the business scope")
        with self.store.tx():
            self.store.run("INSERT INTO memory(session_id, scope, subject, kind, text, source, source_ref, virtual_at, at) "
                           "VALUES (?,?,?,?,?,?,?,?,?)", session_id, scope, subject, kind, text, source, source_ref,
                           self.store.now(session_id), time.time())
            new = int(self.store.run("SELECT last_insert_rowid()")[0][0])
            if replaces is not None:
                self.store.run("UPDATE memory SET replaced_by=? WHERE id=? AND session_id=? AND scope=? AND subject=?", new,
                               replaces, session_id, scope, subject)
            return new

    def read(self, session_id: str, scope: str, subject: str | None = None, kind: str | None = None, *,
             history: bool = False) -> list[dict[str, Any]]:
        """Current entries, oldest first. ``history``: also the replaced and forgotten ones."""
        return self.store.rows("SELECT * FROM memory WHERE session_id=? AND scope=? AND (? IS NULL OR subject=?) AND "
                               "(? IS NULL OR kind=?) AND (? OR (replaced_by IS NULL AND forgotten_at IS NULL)) ORDER BY id",
                               session_id, scope, subject, subject, kind, kind, history)

    # -- promises -----------------------------------------------------------------------------------
    def promise(self, session_id: str, person_id: str, lead_id: str | None, text: str, source_ref: str,
                due: str | None = None) -> None:
        self.store.run("INSERT OR IGNORE INTO commitments(session_id, person_id, lead_id, text, due, source_ref, virtual_at) "
                       "VALUES (?,?,?,?,?,?,?)", session_id, person_id, lead_id, text.strip(), due, source_ref,
                       self.store.now(session_id))

    def promises(self, session_id: str, person_id: str) -> list[dict[str, Any]]:
        return self.store.rows("SELECT * FROM commitments WHERE session_id=? AND person_id=? AND state='open' ORDER BY id",
                               session_id, person_id)

    def close_promise(self, session_id: str, commitment_id: int, state: str) -> None:
        assert state in ("kept", "dropped")
        self.store.run("UPDATE commitments SET state=? WHERE id=? AND session_id=?", state, commitment_id, session_id)

    @staticmethod
    def promises_in(text: str) -> list[str]:
        """Sentences of a message that promise something, for when the agent did not list them itself."""
        return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text.replace("\u2019", "'")) if PROMISE.search(s)]

    # -- forgetting ---------------------------------------------------------------------------------
    def forget(self, session_id: str, person_id: str) -> dict[str, int]:
        """Blank everything this person wrote and everything we noted about or wrote to them. Returns counts, for the trace.
        Rows and keys stay, so nothing can be sent a second time. The opt-out stays."""
        now, done = self.store.now(session_id), {}
        with self.store.tx():
            done["memory"] = self._blank("UPDATE memory SET text=?, forgotten_at=? WHERE session_id=? AND scope='prospect' "
                                         "AND subject=? AND forgotten_at IS NULL", GONE, now, session_id, person_id)
            done["commitments"] = self._blank("UPDATE commitments SET text=? || id, state='dropped' WHERE session_id=? AND "
                                              "person_id=? AND text NOT LIKE '(forgotten)%'", GONE, session_id, person_id)
            blank = json.dumps({"forgotten": True})
            done["events"] = self._blank("UPDATE events SET payload=?, digest=NULL WHERE session_id=? AND person_id=?", blank,
                                         session_id, person_id)
            runs = [r[0] for r in self.store.run("SELECT run_id FROM runs WHERE session_id=? AND json_extract(task, "
                                                 "'$.person_id')=?", session_id, person_id)]
            for run in runs:
                self.store.run("DELETE FROM checkpoints WHERE run_id=?", run)
            self.store.run("UPDATE runs SET state='dropped', reason='the person asked to be forgotten' WHERE session_id=? AND "
                           "state='open' AND json_extract(task, '$.person_id')=?", session_id, person_id)
            self.store.run("UPDATE outbox SET state='refused', reason='the person asked to be forgotten' WHERE session_id=? "
                           "AND person_id=? AND state IN ('held', 'waiting') AND kind<>'record_opt_out'", session_id,
                           person_id)
            self.store.run("UPDATE people SET name='(forgotten)' WHERE session_id=? AND person_id=? AND name<>''", session_id, person_id)
            # The same words also stand in the message as the relay gave it to us, and in what we asked the owner about it.
            self.store.run("UPDATE accepted SET item=json_set(item, '$.args.payload', json(?)) WHERE json_extract(item, '$.args.payload.from_person')=?",
                           blank, person_id)
            self.store.run("UPDATE outbox SET action=json_set(action, '$.args.reason', ?), sent=CASE WHEN sent IS NULL THEN NULL ELSE ? END WHERE session_id=? AND "
                           "kind='request_approval' AND state<>'sending' AND EXISTS (SELECT 1 FROM outbox o WHERE o.session_id=outbox.session_id AND "
                           "o.person_id=? AND instr(json_extract(outbox.action, '$.trigger'), o.key || '#')=1)", GONE, blank, session_id, person_id)
            done["messages"] = self._blank("UPDATE outbox SET action=json_set(action, '$.args', json('{}')), sent=? WHERE "
                                           "session_id=? AND person_id=? AND kind IN ('send_message', 'ask_person') AND "
                                           "state<>'sending'", blank, session_id, person_id)
        return done

    def _blank(self, sql: str, *args: Any) -> int:
        self.store.run(sql, *args)
        return int(self.store.run("SELECT changes()")[0][0])
