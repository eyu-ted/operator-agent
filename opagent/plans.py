"""Follow-up plans: say beforehand what should come of them, look afterwards, and write differently when it was wrong.

A plan is up to eight follow-ups written in the same way (an approach: registry/approaches). Before its first message leaves, the plan
records how many answers it expects. When everybody in it has answered or had four days to, it is scored. The expectation for the next
plan is the first guess mixed with what really came back, so a way that brings nothing falls behind and the next plan uses another one.

    which way     the one we expect most from, never one this person had before. While a full plan is not scored yet, the next one tries
                  another way instead of betting everything on a guess.
    whether       below WORTH_IT percent nobody gets another mail: their time is worth more than that.

Plain code, no model: the same results always give the same plan, and every number can be counted again in the tables.
"""

from __future__ import annotations

from typing import Any

from opagent.memory import Memory
from opagent.pipeline import Pipeline
from opagent.registry import Entry, Registry
from opagent.store import DAY, Store
from opagent.trace import Tracer

ROOM = 8  # follow-ups in one plan
WINDOW_DAYS = 4  # an answer later than this is not credited to the follow-up
OPEN_DAYS = 4  # a plan that does not fill up takes nobody new after this
GIVE_UP_DAYS = 10  # what still waits for the owner's yes then counts as not sent
WEIGHT = 10  # the first guess counts as much as ten follow-ups
WORTH_IT = 5.0  # percent


class Plans:
    def __init__(self, store: Store, registry: Registry, pipeline: Pipeline, memory: Memory, tracer: Tracer) -> None:
        self.store, self.registry, self.pipeline, self.memory, self.tracer = store, registry, pipeline, memory, tracer

    # -- before ---------------------------------------------------------------------------------------
    def assign(self, sid: str, person_id: str, trigger: str, last: bool) -> tuple[str, str] | None:
        """(approach id, what to tell the writer) for this follow-up, or None when it is not worth sending. The same trigger always
        gets the same answer, also after a restart. No approaches in the registry: ("", "") and the writer decides."""
        found = {e.id: e for e in self.registry.all(sid, "approach")}
        if not found:
            return "", ""
        before = self.store.run("SELECT approach FROM plan_sends WHERE session_id=? AND trigger_ref=?", sid, trigger)
        if before and before[0][0] in found:
            return before[0][0], _told(found[before[0][0]])
        had = {r[0] for r in self.store.run("SELECT approach FROM plan_sends WHERE session_id=? AND person_id=?", sid, person_id)}
        fits = [e for e in found.values() if e.id not in had and (last or not e.body.get("only_last"))]
        if not fits:
            return "", ""
        trying = {r["approach"] for r in self._open(sid) if not self._takes_more(sid, r)}
        best = max([e for e in fits if e.id not in trying] or fits, key=lambda e: self.expect(sid, e)[0])
        percent, sent, replies = self.expect(sid, best)
        if percent < WORTH_IT:
            self.tracer.write(sid, step="forecast", outcome="not worth it", trigger=trigger,
                              reason=f"{best.id}, the best way left for {person_id}, brings {percent:.1f}% answers ({replies} of {sent} so far)")
            return None
        with self.store.tx():
            plan = next((r["n"] for r in self._open(sid) if r["approach"] == best.id and self._takes_more(sid, r)), None)
            plan = plan or self._make(sid, best, percent, sent, replies, trying)
            self.store.run("INSERT INTO plan_sends VALUES (?,?,?,?,?,?)", sid, trigger, plan, person_id, best.id, self.store.now(sid))
        return best.id, _told(best)

    def expect(self, sid: str, approach: Entry) -> tuple[float, int, int]:
        """(percent of answers we expect, sent so far, answers so far): the first guess, moved by every scored plan."""
        sent, replies = self.store.run("SELECT COALESCE(SUM(sent), 0), COALESCE(SUM(replies), 0) FROM plans WHERE session_id=? AND approach=? AND "
                                       "state='scored'", sid, approach.id)[0]
        return round((approach.body["expect_percent"] * WEIGHT + 100 * replies) / (WEIGHT + sent), 1), sent, replies

    def _make(self, sid: str, approach: Entry, percent: float, sent: int, replies: int, trying: set[str]) -> int:
        known = f"{replies} answers to {sent} so far" if sent else "a first guess"
        why = f"we expect most from it ({percent:.1f}%, {known})" + (f"; {', '.join(sorted(trying))} is still being tried" if trying else "")
        self.store.run("INSERT INTO plans(session_id, approach, entry, made_at, room, forecast, why) VALUES (?,?,?,?,?,?,?)", sid, approach.id,
                       approach.ref, self.store.now(sid), ROOM, percent, why)
        n = int(self.store.run("SELECT last_insert_rowid()")[0][0])
        self.tracer.write(sid, step="forecast", outcome="made", trigger=f"plan-{n}", plan=n, approach=approach.ref, percent=percent, room=ROOM,
                          reason=f"plan {n}: up to {ROOM} follow-ups the way '{approach.id}'. {why}")
        return n

    # -- after ----------------------------------------------------------------------------------------
    def score(self, sid: str) -> list[str]:
        """Compare every plan that is over with its forecast. What it teaches goes into the work memory, over what was there before."""
        said = []
        for plan in self._open(sid):
            sends = self.sends(sid, plan["n"])
            if self._takes_more(sid, plan) or any(s["state"] == "open" for s in sends):
                continue
            sent, replies = sum(s["state"] in ("answered", "silent") for s in sends), sum(s["state"] == "answered" for s in sends)
            hoped = plan["forecast"] * sent / 100
            verdict = "not sent" if not sent else "as forecast" if abs(replies - hoped) < 1 else "better" if replies > hoped else "worse"
            before = self._ranking(sid)
            self.store.run("UPDATE plans SET state=?, sent=?, replies=?, scored_at=?, verdict=? WHERE n=?", "scored" if sent else "dropped", sent,
                           replies, self.store.now(sid), verdict, plan["n"])
            after = self._ranking(sid)
            now = dict(after).get(plan["approach"], 0.0)
            change = "the order of the ways stays" if [a for a, _ in before] == [a for a, _ in after] else \
                f"next we prefer {after[0][0]} ({after[0][1]:.1f}%) " + ("again" if after[0][0] == before[0][0] else f"over {before[0][0]}")
            text = f"plan {plan['n']}, '{plan['approach']}': we expected {hoped:.1f} answers from {sent} follow-ups, {replies} came: {verdict}. " \
                   f"From this way we now expect {now:.1f}%; {change}."
            self.tracer.write(sid, step="forecast", outcome=verdict, trigger=f"plan-{plan['n']}", plan=plan["n"], approach=plan["entry"],
                              percent=plan["forecast"], expected=round(hoped, 2), sent=sent, replies=replies, now_percent=now, order=after, reason=text)
            if sent:
                old = next(iter(self.memory.read(sid, "work", "session", f"forecast:{plan['approach']}")), None)
                self.memory.write(sid, "work", "session", f"forecast:{plan['approach']}", text, source="system", source_ref=f"plan-{plan['n']}",
                                  replaces=old["id"] if old else None)
            said.append(f"plan {plan['n']} scored: {verdict}")
        return said

    def sends(self, sid: str, plan: int) -> list[dict[str, Any]]:
        """Everybody in a plan. state: answered; silent (the days are over); not sent; open (nobody can say yet)."""
        now, out = self.store.now(sid), []
        for s in self.store.rows("SELECT * FROM plan_sends WHERE session_id=? AND plan=? ORDER BY at, trigger_ref", sid, plan):
            rows = self.store.rows("SELECT state, virtual_at FROM outbox WHERE session_id=? AND person_id=? AND kind='send_message' AND "
                                   "json_extract(action, '$.trigger')=?", sid, s["person_id"], s["trigger_ref"])
            state, at = (rows[0]["state"], rows[0]["virtual_at"]) if rows else ("none", s["at"])
            if state == "done":
                later = [m["virtual_at"] for m in self.pipeline.messages_to(sid, s["person_id"]) if m["virtual_at"] > at]
                until = min([at + WINDOW_DAYS * DAY, *later])  # an answer belongs to the last message before it
                wrote = self.store.run("SELECT COUNT(*) FROM events e WHERE session_id=? AND person_id=? AND kind='mail.received' AND virtual_at BETWEEN "
                                       "? AND ? AND NOT EXISTS (SELECT 1 FROM opt_outs o WHERE o.session_id=e.session_id AND o.source_ref=e.event_id)",
                                       sid, s["person_id"], at, until)[0][0]  # "leave me alone" is no answer we hoped for
                state = "answered" if wrote else "silent" if now >= until else "open"
            else:
                waits = state in ("waiting", "held", "sending", "reask") or state == "none" and now - s["at"] < DAY
                state = "open" if waits and now - s["at"] < GIVE_UP_DAYS * DAY else "not sent"
            out.append({**s, "state": state})
        return out

    # -- helpers --------------------------------------------------------------------------------------
    def _open(self, sid: str) -> list[dict[str, Any]]:
        return self.store.rows("SELECT * FROM plans WHERE session_id=? AND state='open' ORDER BY n", sid)

    def _takes_more(self, sid: str, plan: dict[str, Any]) -> bool:
        held = self.store.run("SELECT COUNT(*) FROM plan_sends WHERE session_id=? AND plan=?", sid, plan["n"])[0][0]
        return held < plan["room"] and self.store.now(sid) - plan["made_at"] < OPEN_DAYS * DAY

    def _ranking(self, sid: str) -> list[tuple[str, float]]:
        ways = [e for e in self.registry.all(sid, "approach") if not e.body.get("only_last")]
        return sorted(((e.id, self.expect(sid, e)[0]) for e in ways), key=lambda x: -x[1])

    def report(self, sid: str) -> list[dict[str, Any]]:
        """Every plan with its forecast and its result, for the files of a run."""
        return [{**p, "people": [{k: s[k] for k in ("person_id", "trigger_ref", "approach", "state")} for s in self.sends(sid, p["n"])]}
                for p in self.store.rows("SELECT * FROM plans WHERE session_id=? ORDER BY n", sid)]


def _told(approach: Entry) -> str:
    return "How to write this one: " + str(approach.body["says"]).strip()
