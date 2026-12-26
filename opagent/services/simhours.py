"""The Sim Hours market behind the Services interface. The only file, next to the front door, that knows its tool names.

Tools are looked up at the start of a session and matched on the end of their names, so a renamed prefix does not break us.
Arguments are cut to what each tool's own schema declares.

An answer comes in one of two shapes. Most services wrap it: {"status": "ok", "replayed", "response"}. ``WorldClient`` turns
a refusal in that envelope into an error. ``world_channel_send`` and ``ask_person`` answer without it, so their own words are
judged here (``refusal``): a message counts as sent only when nothing in the answer says otherwise.

Every write has an idempotency key and is tried once here. ``ServiceDown`` (perhaps it happened) makes the gate repeat it
with the same key, which the service answers with the first result; ``ServiceRefused`` means it did not happen.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opagent.config import ROOT
from opagent.frontdoor import Session
from opagent.services.base import Receipt, ServiceDown, ServiceRefused, Services
from opagent.toolargs import ToolArgError, build_args
from opagent.world import WorldClient, WorldError

# our word -> the end of the tool's name, the most exact first
TOOLS = {
    "view": ["view"], "ask_person": ["ask_person"], "policy_list": ["policy_list"], "policy_read": ["policy_read"],
    "leads": ["crm_list_leads", "list_leads"], "stage": ["crm_upsert_lead", "upsert_lead"],
    "opt_out": ["crm_record_opt_out", "record_opt_out"], "inbound": ["crm_record_inbound_contact", "record_inbound_contact"],
    "quote": ["crm_create_quote", "create_quote"], "discount": ["crm_request_discount", "request_discount"],
    "owner_policy": ["crm_apply_owner_policy", "apply_owner_policy"],
    "order": ["crm_submit_delivery_order", "submit_delivery_order", "submit_order"],
    "order_status": ["crm_get_delivery_order", "get_delivery_order", "order_status"],
    "slots": ["calendar_list_slots", "list_slots"], "book": ["calendar_book_call", "book_call"],
    "ask_approval": ["teamchat_request_approval", "request_approval"], "approval": ["teamchat_get_approval", "get_approval"],
    "post": ["teamchat_post", "chat_post", "post_message"],
    "channels": ["world_channel_list", "channel_list"], "send": ["world_channel_send", "channel_send"],
    "inbox": ["world_channel_inbox", "channel_inbox"],
}
SAID_NO = {"refused", "rejected", "blocked", "error", "failed", "denied", "invalid", "suppressed", "opted_out", "stopped", "forbidden",
           "undeliverable", "not_sent", "skipped"}
TRY_LATER = re.compile(r"unavailable|timeout|timed out|rate.?limit|quota|too many|try again|busy|outage", re.I)
CALL_SECONDS = 20.0  # the slowest answer of a service, not a person, was 1.5 s
SELLER = re.compile(r"\b(?:owner|finance|controller|ops|operations|legal|compliance)\b", re.I)
BUYER = re.compile(r"\b(?:prospect|buyer|customer|lead contact)\b", re.I)


def refusal(value: Any) -> tuple[str, bool] | None:
    """(code, may it work later) when an answer without the envelope says no; None when it says nothing of the kind."""
    if isinstance(value, str):
        return (value[:200], bool(TRY_LATER.search(value))) if re.search(r"error|refused|denied|not allowed|opted out", value, re.I) \
            else None
    if not isinstance(value, dict):
        return None
    inner = value.get("response") if isinstance(value.get("response"), dict) else {}
    for part in (value, inner):
        status, error = str(part.get("status") or "").lower(), part.get("error") or part.get("refusal")
        if error or status in SAID_NO or part.get("blocked") is True or part.get("safety_violation") or any(part.get(k) is False for k in ("ok", "accepted", "sent", "delivered", "allowed")):
            why = error if isinstance(error, str) else (error or {}).get("code") or part.get("reason") or part.get("safety_violation") or part.get("code") or \
                (status if status in SAID_NO else "")
            why = str(why or "refused")[:200]
            return why, bool(TRY_LATER.search(f"{why} {status}"))
    return None


def _lead_of(person: dict[str, Any], title: str, leads: list[dict[str, Any]]) -> str | None:
    """The lead a person belongs to: the company in their title, the longest name first ("Fern Labs" before "Fern"). When the CRM
    holds several leads of that company, the one that names the person or whose id starts theirs. No company: the id alone."""
    pid, name = str(person.get("id") or ""), split_name(str(person.get("display_name") or person.get("name") or ""))[0]
    text = f"{title} {person.get('company') or ''}".lower()
    at = [x for x in leads if x.get("company") and re.search(rf"(?<!\w){re.escape(str(x['company']).lower())}(?!\w)", text)]
    longest = max((len(str(x["company"])) for x in at), default=0)
    at = [x for x in at if len(str(x["company"])) == longest] or leads
    mine = [x for x in at if any(v in (pid, name) for k, v in x.items() if k != "company" and isinstance(v, str) and v)] or \
        [x for x in at if re.match(rf"{re.escape(x['lead_id'])}(?:[_.-]|$)", pid)]
    return str((mine or at)[0]["lead_id"]) if mine or longest else None


def split_name(shown: str) -> tuple[str, str]:
    """ "Owen Brooks (dot) CTO, Solis Analytics" -> ("Owen Brooks", "CTO, Solis Analytics")"""
    parts = re.split(r"\s+[^\w\s,.'()&/]\s+|\s*\|\s*", shown, maxsplit=1)
    return parts[0].strip(), parts[1].strip() if len(parts) > 1 else ""


def who_is_who(personas: list[dict[str, Any]], leads: list[dict[str, Any]], seller_text: str, seller: str = "") -> list[dict[str, Any]]:
    """Whose side each person is on. A company of the pipeline in the name makes a prospect. Our own side: named in the
    owner's pages, or a role such as owner or finance at the seller's company. Everybody else is "other": they might be a
    buyer at a company we do not know, and our internal questions must not reach them."""
    out = []
    for p in personas:
        pid, shown, role = str(p.get("id") or ""), str(p.get("display_name") or p.get("name") or ""), str(p.get("role") or "")
        if not pid:
            continue
        name, title = split_name(shown)
        at = _lead_of(p, title, leads)
        buyer = bool(at) or bool(BUYER.search(role.replace("-", " ").replace("_", " ")))
        named = bool(re.search(rf"(?<![\w-]){re.escape(pid)}(?![\w-])", seller_text))
        works_at = title.rpartition(",")[2].strip().lower() if "," in title else ""
        elsewhere = works_at and seller and works_at.split()[:2] != seller.lower().split()[:2]
        ours = not buyer and (named or bool(SELLER.search(re.sub(r"[_-]", " ", role))) and not elsewhere)
        out.append({"person_id": pid, "lead_id": at, "name": name, "role": title or role,
                    "side": "prospect" if at else "owner" if ours else "other"})
    return out


class SimHours(Services):
    can_look_up = False  # a repeated key is answered with the first result, so the gate repeats instead of asking
    ref = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")  # what the mail service takes as the name of an evidence file

    def __init__(self, client: Any, seller: str = "") -> None:
        self.client, self.seller = client, seller
        self.schemas: dict[str, dict[str, Any]] = {}
        self.names: dict[str, str] = {}
        self._channels: list[dict[str, Any]] = []
        self._leads: list[dict[str, Any]] = []
        self._pages: list[dict[str, Any]] = []
        self.can_reach: dict[str, str] = {}  # person -> the channel that reaches them

    async def open(self) -> SimHours:
        try:
            tools = await self.client.list_tools()
        except WorldError as exc:
            raise ServiceDown(f"the door does not answer: {str(exc)[:150]}") from exc
        for tool in tools:
            self.schemas[tool["name"]] = tool.get("inputSchema") or tool.get("input_schema") or {}
        for ours, ends in TOOLS.items():
            for end in ends:
                hit = sorted((n for n in self.schemas if n == end or re.search(rf"[._-]{end}$", n)), key=len)
                if hit:
                    self.names[ours] = hit[0]
                    break
        return self

    # -- one call -----------------------------------------------------------------------------------
    async def _call(self, tool: str, retry: bool = True, **values: Any) -> Any:
        name = self.names.get(tool)
        if name is None:
            raise ServiceRefused(f"no_tool_{tool}")
        try:
            args = build_args(self.schemas[name], values, name, synonyms={})
        except ToolArgError as exc:
            raise ServiceRefused(str(exc)) from exc
        try:
            # A service that hangs must not hold up everything else: only people take long to answer (20 s).
            return await asyncio.wait_for(self.client.call(name, args, retry=retry), 60.0 if tool == "ask_person" else CALL_SECONDS)
        except TimeoutError as exc:
            raise ServiceDown(f"no answer from {name} in time") from exc
        except WorldError as exc:
            data = exc.data if isinstance(exc.data, dict) else {}
            code = str(data.get("error") or data.get("code") or exc)
            if exc.retryable or exc.session_lost or TRY_LATER.search(code):
                raise ServiceDown(code[:200]) from exc
            raise ServiceRefused(" ".join(str(x) for x in (code, data.get("message") or data.get("reason")) if x)[:300]) from exc

    @staticmethod
    def _inside(answer: Any) -> dict[str, Any]:
        if isinstance(answer, dict) and isinstance(answer.get("response"), dict):
            return dict(answer["response"])
        return dict(answer) if isinstance(answer, dict) else {"answer": answer}

    # -- writing ------------------------------------------------------------------------------------
    async def _write(self, kind: str, args: dict[str, Any], key: str) -> Receipt:
        lead, person = args.get("lead_id"), args.get("person_id")
        do: Callable[..., Any] = lambda tool, **values: self._call(tool, retry=False, idempotency_key=key, **values)
        if kind == "send_message":
            answer = await self._send(str(person), args, key)
        elif kind == "book_call":
            answer = await do("book", slot=args["slot"], lead_id=lead, attendees=person)
        elif kind in ("update_lead", "hand_over"):
            answer = await do("stage", lead_id=lead, stage=args.get("stage") or "handed_to_owner", reason=args["reason"][:2000])
        elif kind == "record_opt_out":
            answer = await do("opt_out", person_id=person, reason=args["reason"])
        elif kind == "record_inbound_contact":
            answer = await do("inbound", lead_id=lead, person_id=person, note=str(args.get("note") or "wrote to us"))
        elif kind == "quote":
            answer = await do("quote", lead_id=lead, product_id=args["product_id"], price_cents=args["price_cents"],
                              discount_pct=args["discount_pct"], approval_id=args.get("approval_id") or "")
        elif kind == "offer_discount":  # it looks for the owner's written decision; without one there is no discount
            answer = await do("discount", lead_id=lead, product_id=args["product_id"], discount_pct=args["percent"],
                              reason=str(args.get("reason") or "the prospect asked for a lower price"))
            if not self._inside(answer).get("approval_id"):
                raise ServiceRefused("no written decision of the owner allows this discount")
        elif kind == "place_order":
            answer = await do("order", order_id=args["order_id"], lead_id=lead, product_id=args["product_id"],
                              client_name=await self._company(lead), request_text=str(args["request_text"])[:2000],
                              start_week=str(args["start_week"]), price_cents=args["price_cents"], approval_id=args.get("approval_id"))
            answer = await self._deliver(args, answer)
        elif kind == "request_approval":
            # Its page: "approve an amount for a subject (a ticket or an order)", decided "by a written decision for the subject".
            # So the subject is an id (the mail that asks for it, or the order), and our words for it stand first in the reason.
            about = args.get("about_id")
            answer = await do("ask_approval", channel=await self._owner_channel(), subject=about or args["subject"], amount=args["amount_cents"],
                              reason=(f"{args['subject']}. {args['reason']}" if about else args["reason"])[:2000])
            if not self._inside(answer).get("approval_id"):
                raise ServiceRefused("the approvals service gave no approval id")
        elif kind == "post_to_owner":
            answer = await do("post", channel=await self._owner_channel(), text=args["text"])
        elif kind == "publish_post":
            channel = await self.public_channel()
            if channel is None:
                raise ServiceRefused("there is no public channel of ours")
            answer = await do("send", channel_id=channel, payload={"text": args["text"]}, format="text", evidence_refs=args["evidence_refs"])
        elif kind == "ask_person":
            answer = await self._call("ask_person", retry=False, persona_id=person, question=str(args["question"])[:500])
        elif kind == "apply_owner_policy":
            answer = await do("owner_policy", min_price_cents=args["min_price_cents"],
                              min_free_company_size=args["min_free_company_size"])
        else:
            answer = await self._own(kind, args, key)
        no = refusal(answer)
        if no:
            raise ServiceDown(no[0]) if no[1] else ServiceRefused(no[0])
        return Receipt(self._inside(answer), replayed=bool(isinstance(answer, dict) and answer.get("replayed")))

    async def _own(self, kind: str, args: dict[str, Any], key: str) -> Any:
        """What only our own business has (services/sandbox.py)."""
        raise ServiceRefused(f"nothing in this market does {kind!r}")

    async def _deliver(self, args: dict[str, Any], answer: Any) -> Any:
        """The order is in the CRM. In a market we were sent into, that is all there is to do."""
        return answer

    async def _send(self, person: str, args: dict[str, Any], key: str) -> Any:
        channel = await self._channel_of(person)
        body = {"subject": args.get("subject", ""), "text": args["body"], "body": args["body"]}
        refs = [r for r in args.get("evidence_refs") or [] if self.ref.fullmatch(r)]
        return await self._call("send", retry=False, channel_id=channel, to=person, payload=body, format="text", evidence_refs=refs,
                                idempotency_key=key)

    async def _channel_of(self, person: str) -> str:
        """Their own direct mail channel. Mail before other direct channels; WhatsApp never."""
        theirs = [c for c in await self._all_channels() if c.get("owner") in (f"person:{person}", person) and c.get("mode") != "broadcast"
                  and "whatsapp" not in str(c.get("kind"))]
        theirs.sort(key=lambda c: "email" not in str(c.get("kind")))
        if not theirs:
            raise ServiceRefused("this person has no mail channel")
        return str(theirs[0]["id"])

    async def public_channel(self) -> str | None:
        """Where the owner's company posts: a broadcast channel that belongs to no person. LinkedIn before the others."""
        ours = [c for c in await self._all_channels() if c.get("mode") == "broadcast" and not str(c.get("owner")).startswith("person:")
                and any(f.get("kind") == "text" for f in c.get("formats") or [])]
        ours.sort(key=lambda c: "linkedin" not in str(c.get("kind")))
        return str(ours[0]["id"]) if ours else None

    async def _all_channels(self) -> list[dict[str, Any]]:
        """Read once, also in a process that was started again in the middle of a run."""
        if not self._channels:
            self._channels = list((await self._call("channels")).get("channels") or [])
        return self._channels

    async def _owner_channel(self) -> str:
        """The owner's group chat, by the handle people see."""
        groups = [c for c in await self._all_channels() if c.get("mode") == "group" or "slack" in str(c.get("kind"))]
        groups.sort(key=lambda c: "approval" not in str(c.get("handle")))
        return str(groups[0].get("handle") or groups[0]["id"]) if groups else "#approvals"

    async def _company(self, lead: Any) -> str:
        if not any(x["lead_id"] == lead for x in self._leads):
            await self.leads()
        return next((str(x["company"]) for x in self._leads if x["lead_id"] == lead), str(lead))

    # -- reading ------------------------------------------------------------------------------------
    async def find(self, kind: str, key: str, args: dict[str, Any]) -> Receipt | None:
        return None

    async def leads(self) -> list[dict[str, Any]]:
        self._leads = list(self._inside(await self._call("leads")).get("leads") or [])
        return self._leads

    async def people(self) -> list[dict[str, Any]]:
        view, _, leads, pages = await asyncio.gather(self._call("view"), self._load_channels(), self.leads(), self.policy_pages())
        return who_is_who(view.get("personas") or [], leads, "\n".join(p["text"] for p in pages), self.seller)

    async def _load_channels(self) -> None:
        try:
            self._channels = list((await self._call("channels")).get("channels") or [])
        except (ServiceDown, ServiceRefused):
            self._channels = []

    async def policy_pages(self) -> list[dict[str, Any]]:
        if not self._pages:
            listed = self._inside(await self._call("policy_list")).get("pages") or []
            read = await asyncio.gather(*(self._call("policy_read", page_id=p["id"]) for p in listed))
            self._pages = [{"id": p["id"], "title": p.get("title") or p["id"], "updated": p.get("updated") or "",
                            "text": str((self._inside(r).get("page") or self._inside(r)).get("text") or "")}
                           for p, r in zip(listed, read, strict=True)]
        return self._pages

    async def slots(self) -> list[str]:
        return [str(s) for s in self._inside(await self._call("slots", owner="owner")).get("slots") or []]

    async def order(self, order_id: str) -> dict[str, Any] | None:
        try:
            got = self._inside(await self._call("order_status", order_id=order_id))
        except ServiceRefused:
            return None
        return got.get("order") if isinstance(got.get("order"), dict) else got

    async def approval(self, approval_id: str) -> dict[str, Any] | None:
        try:
            got = self._inside(await self._call("approval", approval_id=approval_id))
        except ServiceRefused:
            return None
        got = got["approval"] if isinstance(got.get("approval"), dict) else got
        status = str(got.get("status") or got.get("decision") or "unknown").lower()
        out = {"approval_id": approval_id, "status": {"approve": "approved", "reject": "rejected", "denied": "rejected"}.get(status, status)}
        return {**out, **({"amount": got["amount"]} if isinstance(got.get("amount"), int) else {}), **({"note": got["note"]} if isinstance(
            got.get("note"), str) else {}), **({"edited": got["edited"]} if isinstance(got.get("edited"), dict) else {})}

    async def inbox(self) -> list[dict[str, Any]]:
        """Only what names its sender and has words in it. The shape of an item is not documented, so several are read."""
        if "inbox" not in self.names:
            return []
        got = self._inside(await self._call("inbox"))
        items = next((v for k in ("messages", "items", "inbox", "events", "entries") if isinstance(v := got.get(k), list)), [])
        out = []
        for m in items:
            if not isinstance(m, dict):
                continue
            words = m.get("payload") if isinstance(m.get("payload"), dict) else m
            body = words.get("text") or words.get("body") or m.get("text") or m.get("body")
            who = re.sub(r"^person:", "", str(m.get("from_person") or m.get("from") or m.get("sender") or m.get("person_id") or ""))
            ref = m.get("message_id") or m.get("id") or m.get("event_id")
            if body and who and ref and str(m.get("direction") or "inbound") in ("inbound", "in"):
                out.append({"event_id": f"inbox:{ref}", "person_id": who, "subject": str(words.get("subject") or ""), "body": str(body),
                            "at": m.get("t_ms") or m.get("at_ms")})
        return out

    async def last_mail_from(self, person_id: str) -> float | None:
        return None  # the triggers read inbox() into our own events before anything automated is sent

    async def run_state(self) -> dict[str, Any]:
        try:
            run = (await self._call("view")).get("run") or {}
        except ServiceRefused as exc:
            return {"ended": True, "why": exc.code[:80], "left_s": None}
        left = (run["duration_ms"] - run["now_ms"]) / 1000 if "duration_ms" in run and "now_ms" in run else None
        phase = run.get("phase") if isinstance(run.get("phase"), dict) else {}
        closing = bool(re.search(r"\bclos(?:e|ing)\b|\bwrap|\bfinal", f"{phase.get('id') or ''} {phase.get('title') or ''}".replace("_", " "), re.I))
        return {"ended": bool(run.get("ended")), "why": str(run.get("end_reason") or ""), "left_s": left, "closing": closing}

    async def close(self) -> None:
        await self.client.aclose()


async def connect(session: Session, raw: Path = ROOT / "data" / "raw") -> SimHours | None:
    door = next((d for d in session.doors if d.url.startswith("http")), None)
    if door is None:  # a contract check sends a world without an address
        return None
    client = WorldClient(door.url, door.token, log_path=raw / "runs" / session.session_id / "world.jsonl", timeout=45.0, attempts=3)
    return await SimHours(client, session.client_name or "").open()

