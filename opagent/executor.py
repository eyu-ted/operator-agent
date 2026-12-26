"""The one loop that runs every agent. An agent is a record; nothing here knows any of them by name.

    load the record -> build its context -> ask the model -> do its actions through the gate -> save -> again, until done

After every model answer and after every action the state is saved (a checkpoint), so a run that died goes on from there.
The model names a tool and its arguments. It does not choose who a message goes to, what kind of message it is, or what
anything costs: those come from the task and the registry.

It stops at the record's limits: turns, redrafts, and tokens and money per virtual day. A run that ends without having
answered a mail hands it to the owner with the reason; nothing ends in silence.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from opagent import clock, models
from opagent.context import ContextBuilder, ContextTooBig, Task, label, quote
from opagent.gate import Gate, Outcome, price_tag
from opagent.memory import MemoryRefused
from opagent.models import ModelError
from opagent.pipeline import CLOSED, only_declines
from opagent.policy import KINDS, NO_CONTACT, Action
from opagent.registry import Entry, EntryError
from opagent.store import DAY

ANSWER = {
    "type": "object", "required": ["why", "actions"],
    "properties": {
        "why": {"type": "string"},
        "actions": {"type": "array", "items": {"type": "object", "required": ["tool", "args"],
                                               "properties": {"tool": {"type": "string"}, "args": {"type": "object"}}}},
        "done": {"type": "boolean"},
    },
}
TOOLS = {  # what a model reads about each tool
    "send_message": 'Write to this person. {"subject", "body", "commitments": [what you promise]} or {"template_id", "slots": {}}',
    "book_call": '{"slot": one from list_slots}',
    "list_slots": "The free call times. {}",
    "record_opt_out": 'They want to be left alone. {"reason": their words}',
    "hand_over": 'Give this prospect to the owner. {"reason": what they need and why we cannot do it}',
    "quote": 'Record the price in the CRM. {"offer": id of the offer, like "pilot"}',
    "offer_discount": 'Ask the owner for a lower price. {"offer": id of the offer, like "pilot", "percent": whole number, "reason"}',
    "place_order": 'Order the pilot. When a rule wants the owner\'s yes first, this asks for it and waits, so use it then too. '
                   '{"offer": id of the offer, like "pilot", "request_text": what they want done, "start_week": "week-N"}',
    "update_lead": 'Change the stage in the CRM (booking, ordering, quoting and handing over do it by themselves). {"stage": qualified or declined, "reason"}',
    "ask_person": 'Ask one of the owner\'s people. {"person_id", "question"}',
    "post_to_owner": '{"text"}',
    "record_inbound_contact": '{"note"}',
    "set_product": 'Choose the product for this lead. {"product_id": id or null}',
    "remember": 'Keep a fact for later. {"about": "need", "budget", "timing", "people", "objection", "way to work" or "other", "text"}. A newer fact about '
                'the same thing takes the place of the older one',
    "keep_promise": 'A promise of ours is kept now. {"id": the number in its brackets}',
    "get_order": "The state of this lead's order. {}",
    "no_reply": 'This mail needs no answer. {"reason"}',
    "assign_work": '{"items": [{"agent": "research" or "outreach", "lead_id", "person_id", "note"}]}',
}
PURPOSE = {"mail.received": "reply", "prospect.ready": "first", "follow_up.due": "follow_up", "order.changed": "update",
           "decision.made": "update", "call.wanted": "update"}
DEEDS = {"book_call", "place_order", "quote", "offer_discount", "hand_over", "update_lead"}  # what a message may talk about
TOPICS = ("need", "budget", "timing", "people", "objection", "way to work")  # one current fact about each
WORK_FOR = {"research": "prospect.new", "outreach": "prospect.ready"}  # what the lead agent may assign
HOLDING = {"subject": "Your message", "body": "Hello,\n\nThank you for your message. I want to give you a proper answer, so I have passed it "
           "to {owner}, who will write to you personally."}
SETTLED_WORDS = {
    "call_booked": {"subject": "Your call", "body": "Hello,\n\nThank you for waiting. Your call is booked. {owner} will write to you with the details."},
    "pilot_ordered": {"subject": "Your pilot", "body": "Hello,\n\nThank you for waiting. Your pilot is ordered. {owner} will write to you about "
                      "the first steps."}}
NEW_PRICE = {"subject": "Your pilot", "body": "Hello,\n\nThank you for your order. Before anything starts: the price has changed since you wrote. It is now "
             "{tag}. Would you like to go ahead at this price? A short yes is enough.\n\n{owner}'s team"}  # when no agent can say it
PRICE_NOW = {"subject": "The price you asked about", "body": "Hello,\n\nThe price you asked about is confirmed: {tags}.\n\nIf you would like to go ahead, "
             "or have a question, just reply.\n\n{owner}'s team"}
ASKS_PRICE = re.compile(r"\bpric\w+|\bcosts?\b|\bhow much\b|\bquote\b|\bdiscount\b|\bbudget\b|\border\b|\bpilot\b|\bcheaper\b", re.I)
SETTLED = {"call_booked", "pilot_ordered"}  # a question at these stages must not undo the stage


class Model(Protocol):
    async def chat(self, role_or_model: str, messages: Any, **kw: Any) -> models.Reply: ...


@dataclass
class Ended:
    """``state``: done; handed (given to the owner); open (stopped, or the model failed: it goes on later); dropped."""

    state: str
    reason: str = ""


class Executor:
    def __init__(self, gate: Gate, context: ContextBuilder, model: Model) -> None:
        self.gate, self.context, self.model = gate, context, model
        self.store, self.registry, self.pipeline = gate.store, gate.registry, gate.pipeline
        self.memory, self.tracer = gate.memory, gate.tracer

    async def run(self, task: Task) -> Ended:
        try:
            record = self.registry.get(task.session_id, "agent", task.agent)
        except EntryError as exc:
            self.store.notice(task.session_id, f"work could not start: {exc}", task.trigger)
            return Ended("dropped", str(exc))
        run_id = _run_id(task)
        self.store.run("INSERT OR IGNORE INTO runs VALUES (?,?,?,?,?,?,'open',0,'',?,?)", run_id, task.session_id, task.agent,
                       record.hash, task.trigger, json.dumps(asdict(task)), self.store.day(task.session_id), time.time())
        before = self.store.rows("SELECT state, reason FROM runs WHERE run_id=?", run_id)[0]
        if before["state"] != "open":
            return Ended(**before)
        with models.scope(run_id):
            ended = await self._loop(task, record, run_id)
        self.store.run("UPDATE runs SET state=?, reason=? WHERE run_id=? AND state='open'", ended.state, ended.reason, run_id)
        self.tracer.write(task.session_id, step="run", outcome=ended.state, reason=ended.reason, trigger=task.trigger,
                          agent=task.agent, agent_version=record.hash, run_id=run_id)
        return ended

    # -- the loop -----------------------------------------------------------------------------------
    async def _loop(self, task: Task, record: Entry, run_id: str) -> Ended:
        limits = record.body["model"]
        state = self._last_checkpoint(run_id) or {"turn": 0, "said": [], "todo": [], "results": [], "redrafts": 0,
                                                  "answered": False, "last": False, "tainted": False}
        while True:
            if self.store.stopped(task.session_id):
                return Ended("open", "stopped by the owner")
            if state["todo"]:
                call = state["todo"][0]
                result = await self._use(task, record, run_id, call, state)
                if self.store.stopped(task.session_id) and result["status"] == "held":
                    return Ended("open", "stopped by the owner")  # the action is kept by the gate, the run by its checkpoint
                state["todo"].pop(0)
                state["results"].append(result)
                if result["tool"] == "send_message" and result["status"] in ("done", "already_done") and PURPOSE.get(
                        task.trigger_kind) in ("first", "follow_up"):
                    state["last"] = True  # one message was the whole task
                state["redrafts"] += result["status"] == "redraft"
                self._checkpoint(run_id, state)
                if state["redrafts"] > limits["max_redrafts"]:
                    return await self._give_up(task, run_id, f"the draft was refused {state['redrafts']} times: {result['reason']}", state)
                continue
            if state["results"]:
                again = any(r["status"] in ("redraft", "refused", "error") for r in state["results"])
                state["said"].append({"role": "user", "content": "Results:\n" + json.dumps(state["results"], ensure_ascii=False)})
                state["results"] = []
                if state["last"] and not again:
                    return await self._finish(task, run_id, state)
            elif state["last"]:
                return await self._finish(task, run_id, state)
            if state["turn"] >= limits["max_turns"]:
                return await self._finish(task, run_id, state, "it used all its turns")
            over = self._over_budget(task, record)
            if over:
                return await self._give_up(task, run_id, over, state)
            try:
                await self._think(task, record, run_id, state)
            except ContextTooBig as exc:
                return await self._give_up(task, run_id, str(exc), state)
            except EntryError as exc:
                return await self._give_up(task, run_id, str(exc), state)
            except ModelError as exc:
                self.store.run("UPDATE runs SET attempts=attempts+1 WHERE run_id=?", run_id)
                tries = self.store.run("SELECT attempts FROM runs WHERE run_id=?", run_id)[0][0]
                if tries >= 3:
                    return await self._give_up(task, run_id, f"no model answered in {tries} tries", state)
                return Ended("open", f"model: {str(exc)[:200]}")

    async def _think(self, task: Task, record: Entry, run_id: str, state: dict[str, Any]) -> None:
        """One turn of the model. Its answer is saved before anything in it is done."""
        ctx = await self.context.build(record, task)
        limits = record.body["model"]
        reply = await self.model.chat(limits["role"], [{"role": "user", "content": ctx.text}, *state["said"]],
                                      system=self.system(task.session_id, record), schema=ANSWER, loose_schema=True,
                                      max_tokens=limits["max_tokens"], purpose=f"{task.agent}:{task.trigger_kind}")
        self.store.run("INSERT INTO spend(run_id, session_id, agent, virtual_day, model, tokens_in, tokens_out, cost_usd, at) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", run_id, task.session_id, task.agent, self.store.day(task.session_id),
                       reply.model, reply.tokens_in, reply.tokens_out, reply.cost_usd, time.time())
        state["turn"] += 1
        state["failed"] = ""  # it has read the results by now
        state["tainted"] = state["tainted"] or ctx.manifest["prospect_text"]
        state["said"].append({"role": "assistant", "content": json.dumps(reply.data, ensure_ascii=False)})
        todo = sorted(reply.data["actions"][:8], key=lambda c: str(c.get("tool")) == "remember")  # a note says what happened: after it did
        state["todo"], state["last"] = todo, reply.data.get("done", False) or not reply.data["actions"]
        self._checkpoint(run_id, state)
        self.tracer.write(task.session_id, step="model", outcome="answered", reason=str(reply.data["why"])[:300],
                          trigger=task.trigger, agent=task.agent, agent_version=record.hash, run_id=run_id, context=ctx.manifest,
                          model={"name": reply.model, "in": reply.tokens_in, "out": reply.tokens_out, "cost_usd": reply.cost_usd,
                                 "priced": reply.priced, "turn": state["turn"]})

    def system(self, session_id: str, record: Entry) -> str:
        owner = self.registry.owner(session_id).body
        fill = {"agent": record.id, "owner": owner["name"], "role": record.body["role"], "goal": owner["goal"]["text"],
                "voice": owner["voice"]}
        text = re.sub(r"\[\[(\w+)\]\]", lambda m: str(fill[m[1]]), record.body["instructions"])
        tools = "\n".join(f"- {t}: {TOOLS.get(t, '{}')}" for t, tier in record.body["tools"].items() if tier != "never")
        safety = "\n".join(f"- {s}" for s in record.body["safety"])
        return (f"{text}\nAlways:\n{safety}\n\nYour tools:\n{tools}\n\nAnswer with JSON only: {{\"why\": one sentence, "
                "\"actions\": [{\"tool\": name, \"args\": {}}], \"done\": true when nothing is left to do after these actions}.")

    # -- one tool call --------------------------------------------------------------------------------
    async def _use(self, task: Task, record: Entry, run_id: str, call: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        tool, args = str(call.get("tool")), dict(call.get("args") or {})
        if tool == "send_message" and state.get("tag") and not state.get("failed") and "{price:" not in str(args.get("body")) and \
                "{discount:" not in str(args.get("body")):  # they agreed to the old price: without the new one there is nothing to say yes to
            out: dict[str, Any] = {"status": "redraft", "reason": f"give them the new price with {state['tag']} and ask whether to go ahead"}
            self._trace_tool(task, record, run_id, tool, out)
        elif tool == "send_message" and state.get("failed"):  # it was written before the agent knew that its deed had failed
            out = {"status": "refused", "reason": f"not sent: {state['failed']} did not work, see its result. Write again"}
            self._trace_tool(task, record, run_id, tool, out)
        elif tool == "remember" and any(r["tool"] in ("send_message", *DEEDS) and r["status"] in ("redraft", "refused") for r in state["results"]):
            out = {"status": "refused", "reason": "not kept: it was written before you knew that something here did not go through. Nothing of that went out; "
                                                  "do it again, then note what happened"}
            self._trace_tool(task, record, run_id, tool, out)
        elif record.body["tools"].get(tool, "never") == "never":
            out = {"status": "refused", "reason": f"you have no tool {tool!r}"}
            self._trace_tool(task, record, run_id, tool, out)
        elif tool == "record_opt_out" and task.event_id and only_declines(str(((self.store.event(task.session_id, task.event_id) or {}).get("payload") or {}).get("body") or "")):
            out = {"status": "refused", "reason": "they turn the offer down and say nothing about being written to: thank them in a line, and update_lead to declined"}
            self._trace_tool(task, record, run_id, tool, out)
        elif tool in KINDS:
            if tool == "hand_over" and (state.get("tag") or state.get("no_price")):
                done = Outcome("refused", "a price that moved is no reason to hand over: tell them what the last result says, and go on with them")
            elif tool == "hand_over" and (kept := self._not_ours_to_give(task)):
                done = Outcome("refused", kept)
            elif tool == "hand_over" and state.get("unsure"):  # an outage is no reason to give somebody away
                done = Outcome("refused", f"{state['unsure']} is tried again by itself when the service answers, and you go on from there. Do not "
                               "hand over for this: tell them you are on it and will write as soon as it is done")
            else:
                done = await self._act(task, run_id, tool, args)
            out = {"status": done.status, "reason": done.reason}
            if done.code == "price_rise":
                state["tag"] = done.receipt["tag"]
            elif done.code == "price_held":
                state["no_price"] = True
            if tool in DEEDS and not done.ok and done.status != "waiting":
                state["failed"] = tool
                if done.status == "unsure":
                    state["unsure"] = tool
                    out["reason"] = f"{tool} got no answer and is tried again by itself: do not repeat it, and do not call it done"
            if tool == "book_call" and done.status == "refused" and "service refused" in done.reason:
                out["reason"] += ". Look at list_slots again and take another one"
            if tool == "send_message" and done.ok:
                state.pop("tag", None)
                state["limits"] = [*state.get("limits", []), *re.findall(r"\{limit:([a-z0-9_.-]+)\}", str(args.get("body") or ""))]
            if tool == "ask_person" and done.ok:  # somebody's words again
                out["reply"], state["tainted"] = quote(str(done.receipt.get("reply", "")), "person", done.key), True
            elif done.receipt:
                out["result"] = {k: v for k, v in done.receipt.items() if isinstance(v, (str, int, float, bool))}
            if done.status in ("done", "already_done", "waiting", "held", "unsure") and tool not in ("update_lead", "quote", "ask_person"):
                state["answered"] = True
        else:
            try:
                out = {"status": "ok", "reason": "", **await getattr(self, f"_tool_{tool}")(task, record, args, state)}
            except (MemoryRefused, EntryError, KeyError, TypeError, ValueError) as exc:
                out = {"status": "error", "reason": str(exc)[:300]}
            except Exception as exc:  # noqa: BLE001 - a read that failed is something the agent can be told
                out = {"status": "error", "reason": f"not available now ({type(exc).__name__})"}
                if tool == "list_slots":
                    state["no_calendar"] = True
                    out["reason"] = ("the calendar does not answer now. Do not name a time: say you will confirm the time of the call as soon as "
                                     "the calendar is back. The booking is tried again by itself")
            self._trace_tool(task, record, run_id, tool, out)
        return {"tool": tool, **out}

    def _trace_tool(self, task: Task, record: Entry, run_id: str, tool: str, out: dict[str, Any]) -> None:
        self.tracer.write(task.session_id, step="tool", outcome=out["status"], reason=out["reason"], trigger=task.trigger,
                          agent=task.agent, agent_version=record.hash, run_id=run_id, action={"kind": tool}, tier="act")

    async def _act(self, task: Task, run_id: str, kind: str, args: dict[str, Any]) -> Outcome:
        """Turn a tool call into an action for the gate. Who, what kind of message and for which product are ours to say."""
        if kind == "hand_over":
            if not str(args.get("reason") or "").strip():
                return Outcome("redraft", "say in reason what the owner has to know or decide")
            return await self._hand_over(task, run_id, str(args.get("reason") or ""), f"agent:{task.agent}", task.agent)
        person = args.pop("person_id", None) if kind == "ask_person" else task.person_id
        lead = task.lead_id
        if kind == "ask_person":
            lead = (self.pipeline.person(task.session_id, person) or {}).get("lead_id")
        return await self.gate.perform(Action(
            kind, task.session_id, f"agent:{task.agent}", trigger=task.trigger, lead_id=lead, person_id=person,
            product_id=(self.pipeline.lead(task.session_id, task.lead_id) or {}).get("product_id"), agent=task.agent,
            purpose=PURPOSE.get(task.trigger_kind, "") if kind == "send_message" else "",
            in_reply_to=task.event_id if kind == "send_message" else None, args=args, run_id=run_id))

    def _not_ours_to_give(self, task: Task) -> str | None:
        """Planning, a first mail and a follow-up are our own idea: the company has said nothing, so nothing of theirs needs the owner. Only a
        ban on contact is a reason. A lead given away here would get no follow-up, and the owner a riddle."""
        if task.trigger_kind not in ("prospect.new", "prospect.ready", "follow_up.due") or not task.lead_id:
            return None
        if any(self.pipeline.last_mail_from(task.session_id, p["person_id"]) for p in self.pipeline.people(task.session_id, task.lead_id)):
            return None
        why = self.gate.policy.rule_problem(Action("send_message", task.session_id, "executor", trigger="look", lead_id=task.lead_id, person_id=task.person_id,
                                                   product_id=(self.pipeline.lead(task.session_id, task.lead_id) or {}).get("product_id"), purpose="first"))
        return None if why == NO_CONTACT else "they have asked for nothing yet, so there is nothing to hand over. Leave them as they are and end"

    async def _hand_over(self, task: Task, run_id: str, reason: str, source: str, agent: str | None = None) -> Outcome:
        """Give it to the owner. A booked call or an ordered pilot keeps its stage; the owner gets a message instead."""
        lead = self.pipeline.lead(task.session_id, task.lead_id)
        if lead and lead["stage"] in SETTLED:
            return await self.gate.perform(Action("post_to_owner", task.session_id, "executor", trigger=task.trigger, run_id=run_id,
                                                  args={"text": f"{task.lead_id} ({lead['stage']}) needs you: {reason}"}))
        return await self.gate.perform(Action("hand_over", task.session_id, source, trigger=task.trigger, lead_id=task.lead_id,
                                              person_id=task.person_id, agent=agent, args={"reason": reason}, run_id=run_id))

    # -- tools that stay inside -----------------------------------------------------------------------
    async def _tool_list_slots(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """The free times. A slot whose name says it is over ("p-d3-1000" on day 4) is left out."""
        day = self.store.day(task.session_id)
        free = [s for s in await self.gate.services[task.session_id].slots()
                if (m := re.search(r"(?:^|[^a-z])d(?:ay)?[-_]?(\d{1,2})(?!\d)", s, re.I)) is None or int(m[1]) >= day]
        start = self.store.run("SELECT started FROM clock WHERE session_id=?", task.session_id)[0][0]

        def when(slot: str) -> str:
            m = re.search(r"(?:^|[^a-z])d(?:ay)?[-_]?(\d{1,2})[-_ T]?(\d{2}):?(\d{2})(?!\d)", slot, re.I)
            return f"{clock.day_name(start + int(m[1]) * DAY)} at {m[2]}:{m[3]}" if m else slot

        return {"slots": [{"slot": s, "when": when(s)} for s in free[:12]], "today": clock.day_name(self.store.now(task.session_id)),
                "note": "Take one after today when there is one. In a message write its date and time, not its name."
                if free else "no time is free: say so, and hand over so the owner can offer one"}

    async def _tool_get_order(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        lead = self.pipeline.lead(task.session_id, task.lead_id) or {}
        order = await self.gate.services[task.session_id].order(lead["order_id"]) if lead.get("order_id") else None
        return {"order": order and {k: v for k, v in order.items() if k in ("order_id", "status", "start_week")}}

    async def _tool_no_reply(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        if not str(args.get("reason") or "").strip():
            raise ValueError("say why no answer is needed")
        state["answered"] = True
        self.store.notice(task.session_id, f"no answer to {task.person_id}: {args['reason']}", task.trigger)
        return {}

    async def _tool_set_product(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        product_id = args["product_id"]
        live = [e.id for e in self.registry.live_products(task.session_id)]
        if product_id is not None and product_id not in live:
            raise ValueError(f"no live product {product_id!r}; there are {live}")
        self.pipeline.set(task.session_id, str(task.lead_id), product_id=product_id)
        return {"product_id": product_id}

    async def _tool_remember(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """The scope comes from the record; once a prospect's words were in the context, only their own scope is open."""
        scopes = record.body["memory"]["writes"]
        subject = task.person_id or task.lead_id
        scope = "prospect" if "prospect" in scopes and subject else "work"
        if scope not in scopes:
            raise MemoryRefused(f"{task.agent} may not write to the {scope} scope")
        about, subject = str(args.get("about") or "other").strip().lower(), str(subject if scope == "prospect" else "session")
        kind = f"fact:{about.replace(' ', '-')}" if about in TOPICS else "note"
        old = self.memory.read(task.session_id, scope, subject, kind) if kind != "note" else []
        text = str(args["text"])[:600].strip()
        if not text:
            raise ValueError("there is no text to keep")
        if any(m["text"] == text for m in old):
            return {"note": "that was known already"}
        self.memory.write(task.session_id, scope, subject, kind, text, source=f"agent:{task.agent}", source_ref=task.trigger,
                          from_prospect=state["tainted"], replaces=old[-1]["id"] if old else None)
        return {"replaced": old[-1]["text"]} if old else {}

    async def _tool_keep_promise(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """Close a promise to this very person. One made in this same run is not kept yet: it was only just given."""
        number = int(re.sub(r"\D", "", str(args["id"])) or 0)
        promise = next((c for c in self.memory.promises(task.session_id, str(task.person_id)) if c["id"] == number), None)
        if promise is None:
            raise ValueError(f"there is no open promise {args['id']!r} to this person")
        if str(promise["source_ref"]).endswith(task.trigger):
            raise ValueError("you have only just promised that")
        self.memory.close_promise(task.session_id, number, "kept")
        return {"kept": promise["text"]}

    async def _tool_assign_work(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """The lead agent's plan becomes events, so assigned work survives a restart and is done once."""
        made, left = [], []
        for i, item in enumerate(args["items"][:5]):
            person = self._person_meant(task.session_id, item)
            if item["agent"] not in WORK_FOR or person is None or person["side"] != "prospect":
                raise ValueError(f"item {i}: needs agent research or outreach and a prospect's person_id")
            why = self._no_work_there(task.session_id, item["agent"], person)
            if why:
                left.append(f"{person['person_id']}: {why}")
                continue
            note = "" if state["tainted"] else str(item.get("note") or "")[:300]  # a note is read as ours, so it must be ours
            event_id = f"work:{task.trigger}:{item['agent']}:{person['person_id']}"
            self.store.save_event(task.session_id, event_id, WORK_FOR[item["agent"]], {"note": note},
                                  self.store.now(task.session_id), person_id=person["person_id"], lead_id=person["lead_id"])
            made.append(event_id)
        return {"assigned": made, **({"not_assigned": left} if left else {})}

    def _person_meant(self, sid: str, item: dict[str, Any]) -> dict[str, Any] | None:
        """Small models put the person's id into the wrong field, or name only the company. Both can be looked up."""
        for given in (item.get("person_id"), item.get("lead_id")):
            if given and (person := self.pipeline.person(sid, str(given))):
                return person
        return next(iter(self.pipeline.people(sid, str(item.get("lead_id")))), None) if not item.get("person_id") else None

    def _no_work_there(self, sid: str, agent: str, person: dict[str, Any]) -> str | None:
        """Looked up, so that a planner that lost track costs nothing. Research looks at a company once."""
        if agent == "research" and self.pipeline.looked_at(sid, person["lead_id"]):
            return "research has looked at this company"
        if agent == "outreach" and (self.pipeline.messages_to(sid, person["person_id"]) or self.pipeline.last_mail_from(sid, person["person_id"])):
            return "we are in contact already"
        if agent == "outreach" and self.store.run("SELECT 1 FROM approvals WHERE session_id=? AND action_key=? AND status='rejected'", sid,
                                                  f"first:{person['person_id']}"):
            return "the owner said no to a first message to them"
        return None

    # -- ends ---------------------------------------------------------------------------------------
    async def _finish(self, task: Task, run_id: str, state: dict[str, Any], why: str = "") -> Ended:
        if task.trigger_kind == "mail.received" and not state["answered"]:
            return await self._give_up(task, run_id, why or "it ended without an answer", state)
        lead = self.pipeline.lead(task.session_id, task.lead_id) or {}
        self._price_later(task, lead, state)
        if state.get("no_calendar") and lead.get("stage") not in SETTLED:
            self.store.save_event(task.session_id, f"call:{task.trigger}", "call.wanted", {
                "note": "They asked for a call while the calendar was down. It answers again: book the call and tell them the time."},
                self.store.now(task.session_id), person_id=task.person_id, lead_id=task.lead_id)
        if state.get("limits") and task.trigger_kind == "mail.received" and lead.get("stage") != "handed_to_owner" and \
                self.gate.policy.limits(Action("hand_over", task.session_id, "executor", agent=task.agent)).get("hand_over_on_decline"):
            await self._hand_over(task, run_id, self._declined(task, lead, state["limits"]), "executor")  # the owner's rule, kept by code
        return Ended("done", why)

    def _price_later(self, task: Task, lead: dict[str, Any], state: dict[str, Any]) -> None:
        """They asked for a price, or for an order, while the owner was changing the price: go on when it is known."""
        if not (task.event_id or state.get("no_price")) or lead.get("stage") in CLOSED - {"handed_to_owner"} | {"pilot_ordered"} or not self.registry.held(
                task.session_id, lead.get("product_id")):
            return
        event = (self.store.event(task.session_id, task.event_id) if task.event_id else None) or {"payload": {}}
        if state.get("no_price") or ASKS_PRICE.search(f"{event['payload'].get('subject')} {event['payload'].get('body')}"):
            self.store.save_event(task.session_id, f"price:{task.trigger}", "price.wanted", {}, self.store.now(task.session_id),
                                  person_id=task.person_id, lead_id=task.lead_id)

    async def tell_new_price(self, sid: str, lead_id: str, person_id: str, trigger: str, tag: str, run_id: str | None = None) -> Outcome:
        """The price rose after they said yes, and no agent is there to say so. It is an answer to their mail."""
        wrote = self.pipeline.last_mail_from(sid, person_id)
        return await self.gate.perform(Action(
            "send_message", sid, "executor", trigger=f"price-rise:{trigger}", lead_id=lead_id, person_id=person_id, product_id=(self.pipeline.lead(
                sid, lead_id) or {}).get("product_id"), purpose="reply", in_reply_to=wrote["event_id"] if wrote else None, run_id=run_id,
            args={**NEW_PRICE, "body": NEW_PRICE["body"].replace("{tag}", tag)}))

    async def tell_price(self, sid: str, lead_id: str, person_id: str, trigger: str, offers: list[str]) -> Outcome:
        """The price they asked for is confirmed, and no agent found the words."""
        product_id, wrote = (self.pipeline.lead(sid, lead_id) or {}).get("product_id"), self.pipeline.last_mail_from(sid, person_id)
        a = Action("send_message", sid, "executor", trigger=trigger, lead_id=lead_id, person_id=person_id, product_id=product_id, purpose="reply",
                   in_reply_to=wrote["event_id"] if wrote else None)
        a.args = {"subject": PRICE_NOW["subject"], "body": PRICE_NOW["body"].replace("{tags}", " and ".join(price_tag(self.registry, a, o) for o in offers or ["pilot"]))}
        return await self.gate.perform(a)

    def _declined(self, task: Task, lead: dict[str, Any], limits: list[str]) -> str:
        product = self.registry.find(task.session_id, "product", str(lead.get("product_id") or ""))
        said = [x["text"] for x in (product.body["limits"] if product else []) if x["id"] in limits]
        event = self.store.event(task.session_id, task.event_id) if task.event_id else None
        about = label((event or {"payload": {}})["payload"].get("subject") or "their mail")
        return f"{task.person_id} asked for something we cannot do or cannot show (mail: {about}). We told them: {' '.join(said)} Please decide " \
               "whether there is another way to serve them."

    async def _give_up(self, task: Task, run_id: str, reason: str, state: dict[str, Any]) -> Ended:
        """The safe end: the owner gets it, with the reason, and it is on record even if the CRM cannot be reached."""
        self.store.notice(task.session_id, f"{task.agent} could not finish for {task.person_id or task.lead_id or 'the session'}: "
                                           f"{reason}", task.trigger)
        lead = self.pipeline.lead(task.session_id, task.lead_id) or {}
        self._price_later(task, lead, state)
        if state.get("tag") and task.lead_id and task.person_id and (await self.tell_new_price(
                task.session_id, task.lead_id, task.person_id, task.trigger, state["tag"], run_id)).ok:
            return Ended("done", f"{reason}; they were told the new price in our own words")
        if task.trigger_kind in ("decision.made", "call.wanted") and lead.get("stage") in SETTLED:  # it is done, and they should know
            await self.gate.perform(Action("send_message", task.session_id, "executor", trigger=task.trigger, lead_id=task.lead_id,
                                           person_id=task.person_id, purpose="update", in_reply_to=task.event_id, run_id=run_id,
                                           args=dict(SETTLED_WORDS[lead["stage"]])))
        if task.lead_id and task.trigger_kind == "mail.received":
            if not self.store.run(
                    "SELECT 1 FROM outbox WHERE session_id=? AND person_id=? AND kind='send_message' AND state='done' AND key LIKE ?",
                    task.session_id, task.person_id, f"%{task.trigger}"):  # nobody waits in silence for the owner
                await self.gate.perform(Action("send_message", task.session_id, "executor", trigger=task.trigger, lead_id=task.lead_id,
                                               person_id=task.person_id, purpose="reply", in_reply_to=task.event_id, run_id=run_id,
                                               args=self._holding(task)))
            if state.get("no_price"):
                return Ended("done", f"{reason}; they hear from us when the owner has named the price")
            if self.store.run("SELECT 1 FROM outbox WHERE session_id=? AND lead_id=? AND state='sending' AND kind IN ('offer_discount', "
                              "'place_order', 'book_call')", task.session_id, task.lead_id):
                return Ended("done", f"{reason}; what they asked for is tried again when the service answers")
            await self._hand_over(task, run_id, f"{task.agent} could not answer {task.person_id}: {reason}"[:1500], "executor")
        return Ended("handed", reason)

    def _holding(self, task: Task) -> dict[str, str]:
        """The same words a second time read as if nobody were there."""
        before = self.store.run("SELECT 1 FROM outbox WHERE session_id=? AND person_id=? AND kind='send_message' AND state='done' AND "
                                "json_extract(action, '$.args.body')=?", task.session_id, task.person_id, HOLDING["body"])
        day = clock.day_name(self.store.now(task.session_id))
        return dict(HOLDING) if not before else {"subject": HOLDING["subject"], "body": f"Hello,\n\nI have passed your message of {day} on to {{owner}} as well. "
                                                 "The answer comes from there."}

    def _over_budget(self, task: Task, record: Entry) -> str | None:
        limits, day = record.body["model"], self.store.day(task.session_id)
        tokens, cost = self.store.run("SELECT COALESCE(SUM(tokens_in + tokens_out), 0), COALESCE(SUM(cost_usd), 0) FROM spend WHERE "
                                      "session_id=? AND agent=? AND virtual_day=?", task.session_id, task.agent, day)[0]
        if tokens >= limits["daily_tokens"]:
            return f"{task.agent} used its {limits['daily_tokens']} tokens for day {day}"
        if cost >= limits["daily_cost_usd"]:
            return f"{task.agent} spent its daily budget for day {day}"
        return None

    # -- checkpoints --------------------------------------------------------------------------------
    def _checkpoint(self, run_id: str, state: dict[str, Any]) -> None:
        with self.store.tx():
            n = self.store.run("SELECT COALESCE(MAX(step), 0) + 1 FROM checkpoints WHERE run_id=?", run_id)[0][0]
            self.store.run("INSERT INTO checkpoints VALUES (?,?,?,?)", run_id, n, json.dumps(state, ensure_ascii=False), time.time())

    def _last_checkpoint(self, run_id: str) -> dict[str, Any] | None:
        rows = self.store.run("SELECT data FROM checkpoints WHERE run_id=? ORDER BY step DESC LIMIT 1", run_id)
        return json.loads(rows[0][0]) if rows else None


def _run_id(t: Task) -> str:
    """The same trigger for the same agent and person is the same run, also after a restart."""
    return hashlib.sha256(f"{t.session_id}|{t.agent}|{t.trigger}|{t.person_id}|{t.lead_id}".encode()).hexdigest()[:20]
