"""Who is who, where each prospect stands, and who must be left alone.

``pipeline.stage`` is what we know; ``crm_stage`` is what the owner's CRM was last told. When they differ, the heartbeat
updates the CRM. An opt-out has no method that removes it.
"""

from __future__ import annotations

import re
from typing import Any

from opagent.store import Store

STAGES = ("new", "contacted", "qualified", "call_booked", "proposal_sent", "pilot_ordered", "handed_to_owner", "declined",
          "opted_out", "closed_lost")
CLOSED = {"declined", "opted_out", "closed_lost", "handed_to_owner"}  # nobody is followed up in these

# Plain words that always mean "leave me alone". Each names the writer ("me", "us"), so that "we want to stop writing tests
# by hand" or "do you have an opt-out for telemetry?" does not end a conversation for ever. Anything less clear is left to
# the conversation agent, which has record_opt_out.
OPT_OUT = re.compile(
    r"^\W*(?:please )?unsubscribe\b|\bunsubscribe (?:me|us)\b|\bplease unsubscribe\b|"
    r"\bopt (?:me|us) out\b|\b(?:i|we)(?:'d| would| want| wish)?(?: like)?(?: to)? opt(?:ing)? out\b|"
    r"\bremove (?:me|us) from\b|\btake (?:me|us) off (?:your|this|the)\b[^.!?]{0,20}\blist\b|"
    r"\bstop (?:e?-?mailing|contacting|messaging|writing to|sending) (?:me|us)\b|"
    r"\bstop (?:e?-?mailing|contacting)\s*(?:[.!]|$)|"
    r"\b(?:do not|don't|never) (?:e?-?mail|contact|write to|message) (?:me|us)\b|\bleave (?:me|us) alone\b", re.I | re.M)


# "Forget me" in plain words: what we hold about the writer has to go. "Our nightly job has to delete our records" is a wish for work.
FORGET = re.compile(
    r"\b(?:delete|erase|remove|wipe|destroy)\b[^.!?\n]{0,40}\bmy (?:personal |contact )?(?:data|details|e?-?mail address|address)\b|"
    r"\b(?:delete|erase|remove|wipe|destroy)\b[^.!?\n]{0,30}\byou (?:have|hold|keep|store|stored|noted|know|saved)\b[^.!?\n]{0,25}\b(?:about|on) (?:me|us)\b|"
    r"\bright to be forgotten\b|\b(?:please |to )forget (?:me|us)(?=\W|$)(?! (?:not|when|if))", re.I)


def own_words(text: str) -> str:
    """Without quoted lines ("> ..."), which are somebody else's."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">")).replace("\u2019", "'")


def asks_to_be_forgotten(text: str) -> bool:
    """True when they ask us to delete what we hold about them. A question ("how do you delete my data?") is not a request."""
    return any(FORGET.search(s) and not re.match(r"\W*(?:how|when|do|does|what|would|is|are)\b", s, re.I)
               for s in re.split(r"(?<=[.!?])\s+|\n+", own_words(text)))


def asks_to_stop(text: str) -> bool:
    """True for a clear opt-out in the person's own words (quoted lines, "> ...", are somebody else's)."""
    return bool(OPT_OUT.search(own_words(text)))


# A plain no to the offer. It counts as no more than that only when nothing in the mail speaks of being written to: in doubt it stays an opt-out.
THANKS = re.compile(r"\b(?:thanks|thank you)(?: again| so much| very much)?,? for (?:(?:reaching|getting|being) (?:out|in touch)|writing|contacting|(?:your|the) (?:\w+ )?(?:e-?mail|mail|message|note|offer))"
                    r"(?: to (?:me|us))?|\b(?:last|past) (?:week|month|quarter|year|spring|summer|autumn|winter)\b", re.I)  # says nothing about later mails
SAYS_NO = re.compile(r"\bno,? (?:but )?(?:many )?(?:thanks?|thank you)\b|\bnot interested\b|\bno interest\b|\b(?:we|i)(?:'ll| will)? pass\b|\bpass on (?:this|it|your offer)\b|"
                     r"\bnot (?:a fit|for us)\b|\b(?:do not|don't) need (?:it|this|your)\b|\bdecided against\b|\bwent with (?:another|a different|someone|somebody)\b", re.I)
ON_CONTACT = re.compile(r"\b(?:e-?mail|mail|messag|writ|wrote|contact|hear|call|phone|reach|list|again|bother|disturb|leave|alone|stop|quit|unsubscri|remov|delet|eras|forget|"
                        r"spam|inbox|further|any ?more|privacy|data|follow)\w*|\b(?:never|ever|last|opt|opted|no more|go away)\b", re.I)
LATER = re.compile(r"\b(?:now|later|yet|moment|today|currently|spring|summer|autumn|winter|week|month|quarter|year|until|maybe|perhaps)\w*", re.I)


def only_declines(text: str) -> bool:
    """True when they turn the offer down and say nothing about being contacted: that is declined, not a wish to be left alone."""
    words = own_words(text)
    return bool(SAYS_NO.search(words)) and not ON_CONTACT.search(THANKS.sub(" ", words))


def for_good(text: str) -> bool:
    """A no without "not now" in it."""
    return not LATER.search(THANKS.sub(" ", own_words(text)))


class Pipeline:
    def __init__(self, store: Store) -> None:
        self.store = store

    def add_lead(self, session_id: str, lead_id: str, company: str, size: int | None = None, stage: str = "new",
                 about: str = "") -> None:
        """What the CRM says about a lead. Somebody may have written before we read it: then the company and its size are filled
        in now. Where the lead stands is ours to know. ``about``: what the CRM notes on the company, which research reads."""
        self.store.run("INSERT INTO pipeline(session_id, lead_id, company, size, stage, crm_stage, about) VALUES (?,?,?,?,?,?,?) ON CONFLICT("
                       "session_id, lead_id) DO UPDATE SET company=CASE WHEN excluded.company<>excluded.lead_id THEN excluded.company ELSE company "
                       "END, size=COALESCE(excluded.size, size), about=CASE WHEN excluded.about<>'' THEN excluded.about ELSE about END",
                       session_id, lead_id, company, size, stage, stage, about)

    def add_person(self, session_id: str, person_id: str, lead_id: str | None, name: str = "", role: str = "",
                   side: str = "prospect") -> None:
        """Known better later: a name, a role or a company fills an empty place. Whose side somebody is on changes only while we know
        nothing about them but their id, or did not know the side."""
        self.store.run("INSERT INTO people VALUES (?,?,?,?,?,?) ON CONFLICT(session_id, person_id) DO UPDATE SET lead_id=COALESCE(lead_id, "
                       "excluded.lead_id), name=CASE WHEN name='' THEN excluded.name ELSE name END, role=CASE WHEN role='' THEN excluded.role ELSE "
                       "role END, side=CASE WHEN side='other' OR (name='' AND role='') THEN excluded.side ELSE side END", session_id, person_id,
                       lead_id, name, role, side)

    def is_buyer(self, session_id: str, person_id: str, lead_id: str) -> None:
        """An event says which lead this person writes for. That beats our guess from their name."""
        self.store.run("UPDATE people SET side='prospect', lead_id=? WHERE session_id=? AND person_id=? AND side<>'owner'", lead_id, session_id,
                       person_id)

    def lead(self, session_id: str, lead_id: str | None) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT * FROM pipeline WHERE session_id=? AND lead_id=?", session_id, lead_id)
        return rows[0] if rows else None

    def leads(self, session_id: str) -> list[dict[str, Any]]:
        return self.store.rows("SELECT * FROM pipeline WHERE session_id=? ORDER BY lead_id", session_id)

    def person(self, session_id: str, person_id: str | None) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT * FROM people WHERE session_id=? AND person_id=?", session_id, person_id)
        return rows[0] if rows else None

    def people(self, session_id: str, lead_id: str | None = None, side: str = "prospect") -> list[dict[str, Any]]:
        return self.store.rows("SELECT * FROM people WHERE session_id=? AND side=? AND (? IS NULL OR lead_id=?) ORDER BY "
                               "person_id", session_id, side, lead_id, lead_id)

    def set(self, session_id: str, lead_id: str, **fields: Any) -> None:
        names = [n for n in fields if n in {"stage", "crm_stage", "reason", "product_id", "next_due", "due_person", "order_id",
                                            "order_state"}]
        assert len(names) == len(fields), f"unknown field in {fields}"
        self.store.run(f"UPDATE pipeline SET {', '.join(f'{n}=?' for n in names)} WHERE session_id=? AND lead_id=?",
                       *(fields[n] for n in names), session_id, lead_id)

    # -- opt-outs -----------------------------------------------------------------------------------
    def opt_out(self, session_id: str, person_id: str, reason: str, source_ref: str) -> None:
        """Saved for ever. The first record stays; there is no way back in this system."""
        self.store.run("INSERT OR IGNORE INTO opt_outs VALUES (?,?,?,?,?)", session_id, person_id, reason, source_ref,
                       self.store.now(session_id))

    def opted_out(self, session_id: str, person_id: str | None) -> bool:
        return bool(self.store.run("SELECT 1 FROM opt_outs WHERE session_id=? AND person_id=?", session_id, person_id))

    def company_opt_out(self, session_id: str, person_id: str) -> bool:
        """True when somebody else at this person's company (also under another lead) asked to be left alone."""
        return bool(self.store.run(
            "SELECT 1 FROM opt_outs o JOIN people p ON p.session_id=o.session_id AND p.person_id=o.person_id "
            "JOIN pipeline l ON l.session_id=p.session_id AND l.lead_id=p.lead_id WHERE o.session_id=? AND o.person_id<>? "
            "AND lower(trim(l.company)) = (SELECT lower(trim(l2.company)) FROM people p2 JOIN pipeline l2 ON "
            "l2.session_id=p2.session_id AND l2.lead_id=p2.lead_id WHERE p2.session_id=? AND p2.person_id=?)",
            session_id, person_id, session_id, person_id))

    # -- what was said ------------------------------------------------------------------------------
    def last_mail_from(self, session_id: str, person_id: str) -> dict[str, Any] | None:
        rows = self.store.rows("SELECT event_id, virtual_at, at FROM events WHERE session_id=? AND person_id=? AND "
                               "kind='mail.received' ORDER BY rowid DESC LIMIT 1", session_id, person_id)
        return rows[0] if rows else None

    def messages_to(self, session_id: str, person_id: str, purpose: str | None = None) -> list[dict[str, Any]]:
        """Messages that went out to this person, oldest first."""
        return self.store.rows("SELECT key, purpose, sent, virtual_at, at FROM outbox WHERE session_id=? AND person_id=? AND "
                               "kind='send_message' AND state='done' AND (? IS NULL OR purpose=?) ORDER BY at, rowid",
                               session_id, person_id, purpose, purpose)

    def waiting_for_research(self, session_id: str) -> list[dict[str, Any]]:
        return [x for x in self.leads(session_id) if x["stage"] == "new" and not self.looked_at(session_id, x["lead_id"])]

    def looked_at(self, session_id: str, lead_id: str | None) -> bool:
        """Research has finished with this company, or is at it."""
        return bool(self.store.run("SELECT 1 FROM events WHERE session_id=? AND lead_id=? AND kind='prospect.new'", session_id, lead_id))

    def counts(self, session_id: str) -> dict[str, int]:
        return dict(self.store.run("SELECT stage, COUNT(*) FROM pipeline WHERE session_id=? GROUP BY stage", session_id))
