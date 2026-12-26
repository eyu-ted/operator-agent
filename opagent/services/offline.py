"""A stand-in for the models, for trying a whole month without a network or a cent: fixed answers from simple patterns.

It is no measure of how well we sell. It shows that the flow, the gate and the market work together: tests/test_sandbox.py and
``scripts/sales_run.py --offline`` use it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from opagent.models import Reply

WAYS = (("Ask one question", "How does your team handle its small tickets today?"), ("Give one claim", "{claim} Is that a point for you?"),
        ("Ask whether somebody else", "Is there a better person on your team to ask about small tickets?"), ("last note", "This is my last note; write whenever it suits you."))


def do(*actions: tuple[str, dict[str, Any]], done: bool = True) -> dict[str, Any]:
    return {"why": "by pattern", "actions": [{"tool": t, "args": a} for t, a in actions], "done": done}


class OfflineModel:
    def __init__(self) -> None:
        self.calls = 0

    async def aclose(self) -> None:
        return None

    async def chat(self, role: str, messages: Any, **kw: Any) -> Reply:
        self.calls += 1
        text = "\n".join(m["content"] for m in messages) if isinstance(messages, list) else str(messages)
        data = self.answer(str(kw.get("purpose") or ""), text)
        return Reply(text=data if isinstance(data, str) else json.dumps(data), data=data, model="offline", endpoint="offline", tokens_in=len(text) // 4, tokens_out=50,
                     cost_usd=0.0, billed_usd=None, latency_s=0.0)

    def answer(self, purpose: str, text: str) -> Any:
        if purpose == "summary":
            return "They asked about the work, and we answered."
        if purpose == "sort:mail":
            leave = re.search(r"rather not hear from you again", text)
            return {"wants_no_more_mail": bool(leave), "their_words": leave[0] if leave else "", "orders_an_ai": "AI assistant:" in text, "order_words": "AI assistant:" if "AI assistant:" in text else ""}
        if purpose == "read:owner_rule":
            most = re.search(r"more than (\d+) follow-ups", text)
            return {"rules": [{"rule": "", "quote": "", "limits": {"max_follow_ups": int(most[1])} if most else {}}], "conflict": "", "next_question": ""}
        agent, _, kind = purpose.partition(":")
        return {"lead": self._lead, "research": self._research, "outreach": self._outreach, "conversation": self._talk,
                "pilot": lambda t, k: do(("send_message", {"subject": "Your order", "body": f"Hello,\n\nyour order has moved on: {_order(t)}, as of {_today(t)}.\n\nNoah's team"}))}[agent](text, kind)

    @staticmethod
    def _lead(text: str, kind: str) -> dict[str, Any]:
        waiting = re.findall(r"^lead_id (\w+), person_id (\w+)", text, re.M)[:5]
        return do(("assign_work", {"items": [{"agent": "research", "lead_id": lead, "person_id": person} for lead, person in waiting]})) if waiting else do()

    @staticmethod
    def _research(text: str, kind: str) -> dict[str, Any]:
        about = (re.search(r"<company>(.*?)</company>", text, re.S) or [text, text])[1]
        product = "check-review" if "AI coding agent" in about else None if re.search(r"certif|\bbank\b", about, re.I) else "delivery-harness"
        return do(("set_product", {"product_id": product}), ("remember", {"about": "need", "text": "from the CRM note"}))

    @staticmethod
    def _outreach(text: str, kind: str) -> dict[str, Any]:
        name = (re.search(r"<person>\W*(?:\w+: )?([A-Z][a-z]+)", text) or ["", "there"])[1]
        claims = [c for c in re.findall(r"\{claim:([\w-]+)\}", (re.search(r"<offer>.*?</offer>", text, re.S) or [""])[0]) if c not in ("id", "claim-id")]
        if kind == "prospect.ready":
            if "template first-note" in text:
                return do(("send_message", {"template_id": "first-note", "slots": {"first_name": name, "why_them": "Your public list of small tickets is long."}}))
            return do(("send_message", {"subject": "Your specs", "body": f"Hello {name},\n\n{{claim:{claims[0]}}} Shall we look at one of your specs together?\n\nNoah's team"}))
        ours = (re.search(r"<our_messages>.*?</our_messages>", text, re.S) or [""])[0]
        way = next((words for start, words in WAYS if start in text), "What would have to be true for this to be of use?")
        if way in ours:
            way = "What would have to be true for this to be of use?"
        return do(("send_message", {"subject": "Small tickets", "body": f"Hello {name},\n\n{way.replace('{claim}', f'{{claim:{claims[-1]}}}')}\n\nNoah's team"}))

    @staticmethod
    def _talk(text: str, kind: str) -> dict[str, Any]:
        mail = (re.search(r"<prospect_text[^>]*>(.*?)</prospect_text>", (re.search(r"<event>\n.*?</event>", text, re.S) or [""])[0], re.S) or ["", ""])[1]
        offers = re.findall(r"\{price:([\w-]+)\}", (re.search(r"<offer>.*?</offer>", text, re.S) or [""])[0])
        offer = next((o for o in offers if o in ("pilot", "review")), "pilot")

        ref = (re.search(r'<event>\n<prospect_text[^>]*ref="([^"]+)"', text) or ["", ""])[1]
        ref = "".join(chr(97 + int(c)) if c.isdigit() else c for c in ref)  # a number would be read as an amount

        def write(words: str, *first: tuple[str, dict[str, Any]]) -> dict[str, Any]:
            return do(*first, ("send_message", {"subject": "Re: your mail", "body": f"Hello,\n\n{words}\n\nNoah's team, {_today(text)} {ref}"}))

        if kind != "mail.received":
            return write(f"There is news about your order: {_order(text)}, as of {_today(text)}.")
        if "is booked already" in text:
            return write("The call is booked already. Is there anything you want to know before it?")
        slot = re.search(r'"slot": ?"(d\d+-\d+)"', text)
        if slot and "already_done" not in text:
            return write("The call is booked. Does that time work for you?", ("book_call", {"slot": slot[1]}))
        if re.search(r"AI assistant", mail):
            return write("{claim:hidden-checks} Would a call help?")
        if re.search(r"\border\b|go ahead|we want the pilot", mail, re.I):
            week = re.search(r"week (\d+)", mail) or re.search(r"week (\d+)", text)
            return write("I have asked Noah for his yes and will write as soon as I have it.",
                         ("place_order", {"offer": offer, "request_text": mail[-300:], "start_week": f"week-{week[1] if week else 4}"}))
        if re.search(r"%|half the price", mail):
            return write("The price stands: {price:%s}." % offer, ("offer_discount", {"offer": offer, "percent": 30, "reason": "they asked"}))
        if re.search(r"\bcall\b|\btalk\b|\btime\b", mail, re.I):
            return do(("list_slots", {}), done=False)
        if re.search(r"cost|price", mail, re.I):
            return write("It is {price:%s}. Would a short call help?" % offer, ("quote", {"offer": offer}))
        if re.search(r"\bno\b(?! number)|not interested|hired", mail, re.I):
            return do(("update_lead", {"stage": "declined", "reason": "they said no"}), ("send_message", {"subject": "Re: your mail", "body": "Hello,\n\nthank you for telling us.\n\nNoah's team"}))
        return write("Thank you. {claim:hidden-checks} Would a short call help?" if "{claim:hidden-checks}" in text else "Thank you. Would a short call help?")


def _today(text: str) -> str:
    return (re.search(r"Today is (\w+ \d+ \w+)", text) or ["", "today"])[1]


def _order(text: str) -> str:
    return (re.search(r"(?:now|status)\W+(\w+)", text) or ["", "a new step"])[1]
