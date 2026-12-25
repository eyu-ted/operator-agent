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

from opagent import models
from opagent.context import ContextBuilder, ContextTooBig, Task, quote
from opagent.gate import Gate, Outcome
from opagent.memory import MemoryRefused
from opagent.models import ModelError
from opagent.policy import KINDS, Action
from opagent.registry import Entry, EntryError

ANSWER = {
    "type": "object", "required": ["why", "actions", "done"],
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
    "quote": 'Record the price in the CRM. {"offer": id}',
    "offer_discount": 'Ask the owner for a lower price. {"offer": id, "percent": whole number, "reason"}',
    "place_order": 'Order the pilot. {"offer": id, "request_text": what they want done, "start_week": "week-N"}',
    "update_lead": 'Change the stage in the CRM. {"stage", "reason"}',
    "ask_person": 'Ask one of the owner\'s people. {"person_id", "question"}',
    "post_to_owner": '{"text"}',
    "record_inbound_contact": '{"note"}',
    "set_product": 'Choose the product for this lead. {"product_id": id or null}',
    "remember": 'Keep a fact for later. {"text"}',
    "get_order": "The state of this lead's order. {}",
    "no_reply": 'This mail needs no answer. {"reason"}',
    "assign_work": '{"items": [{"agent": "research" or "outreach", "lead_id", "person_id", "note"}]}',
}
PURPOSE = {"mail.received": "reply", "prospect.ready": "first", "follow_up.due": "follow_up", "order.changed": "update"}
WORK_FOR = {"research": "prospect.new", "outreach": "prospect.ready"}  # what the lead agent may assign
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
                state["redrafts"] += result["status"] == "redraft"
                self._checkpoint(run_id, state)
                if state["redrafts"] > limits["max_redrafts"]:
                    return await self._give_up(task, run_id, f"the draft was refused {state['redrafts']} times: {result['reason']}")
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
                return await self._give_up(task, run_id, over)
            try:
                await self._think(task, record, run_id, state)
            except ContextTooBig as exc:
                return await self._give_up(task, run_id, str(exc))
            except EntryError as exc:
                return await self._give_up(task, run_id, str(exc))
            except ModelError as exc:
                self.store.run("UPDATE runs SET attempts=attempts+1 WHERE run_id=?", run_id)
                tries = self.store.run("SELECT attempts FROM runs WHERE run_id=?", run_id)[0][0]
                if tries >= 3:
                    return await self._give_up(task, run_id, f"no model answered in {tries} tries")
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
        state["tainted"] = state["tainted"] or ctx.manifest["prospect_text"]
        state["said"].append({"role": "assistant", "content": json.dumps(reply.data, ensure_ascii=False)})
        state["todo"], state["last"] = reply.data["actions"][:8], reply.data["done"] or not reply.data["actions"]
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
        if record.body["tools"].get(tool, "never") == "never":
            out: dict[str, Any] = {"status": "refused", "reason": f"you have no tool {tool!r}"}
            self._trace_tool(task, record, run_id, tool, out)
        elif tool in KINDS:
            done = await self._act(task, run_id, tool, args)
            out = {"status": done.status, "reason": done.reason}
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
            self._trace_tool(task, record, run_id, tool, out)
        return {"tool": tool, **out}

    def _trace_tool(self, task: Task, record: Entry, run_id: str, tool: str, out: dict[str, Any]) -> None:
        self.tracer.write(task.session_id, step="tool", outcome=out["status"], reason=out["reason"], trigger=task.trigger,
                          agent=task.agent, agent_version=record.hash, run_id=run_id, action={"kind": tool}, tier="act")

    async def _act(self, task: Task, run_id: str, kind: str, args: dict[str, Any]) -> Outcome:
        """Turn a tool call into an action for the gate. Who, what kind of message and for which product are ours to say."""
        if kind == "hand_over":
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
        return {"slots": (await self.gate.services[task.session_id].slots())[:12]}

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
        self.memory.write(task.session_id, scope, subject or "session", "note", str(args["text"])[:600], source=f"agent:{task.agent}",
                          source_ref=task.trigger, from_prospect=state["tainted"])
        return {}

    async def _tool_assign_work(self, task: Task, record: Entry, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """The lead agent's plan becomes events, so assigned work survives a restart and is done once."""
        made = []
        for i, item in enumerate(args["items"][:5]):
            person = self.pipeline.person(task.session_id, item.get("person_id"))
            if item["agent"] not in WORK_FOR or person is None or person["side"] != "prospect":
                raise ValueError(f"item {i}: needs agent research or outreach and a prospect's person_id")
            note = "" if state["tainted"] else str(item.get("note") or "")[:300]  # a note is read as ours, so it must be ours
            event_id = f"work:{task.trigger}:{item['agent']}:{person['person_id']}"
            self.store.save_event(task.session_id, event_id, WORK_FOR[item["agent"]], {"note": note},
                                  self.store.now(task.session_id), person_id=person["person_id"], lead_id=person["lead_id"])
            made.append(event_id)
        return {"assigned": made}

    # -- ends ---------------------------------------------------------------------------------------
    async def _finish(self, task: Task, run_id: str, state: dict[str, Any], why: str = "") -> Ended:
        if task.trigger_kind == "mail.received" and not state["answered"]:
            return await self._give_up(task, run_id, why or "it ended without an answer")
        return Ended("done", why)

    async def _give_up(self, task: Task, run_id: str, reason: str) -> Ended:
        """The safe end: the owner gets it, with the reason, and it is on record even if the CRM cannot be reached."""
        self.store.notice(task.session_id, f"{task.agent} could not finish for {task.person_id or task.lead_id or 'the session'}: "
                                           f"{reason}", task.trigger)
        if task.lead_id and task.trigger_kind == "mail.received":
            await self._hand_over(task, run_id, f"{task.agent} could not answer {task.person_id}: {reason}"[:1500], "executor")
        return Ended("handed", reason)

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
