# Copied from halden-factory (Week 2, ours): factory/models.py. Changed: this project's roles come from config as
# explicit provider:model lists; the Sim Hours gateway, sandbox, Anthropic-style and model-guessing parts are gone.
"""One client for every model call, and the cost ledger behind it.

Roles (config.MODEL_ROLES; MODEL_<ROLE> in the environment replaces one):
  writer     text a prospect reads
  reader     the owner's pages and answers, turned into registry entries
  sorter     classification and short summaries
  simulator  plays the prospects in our own market
Each role is a list of "provider:model id", first choice first. When a model gives up after its retries, the next one
in the list takes over. A call may also name one "provider:model id" itself; then nothing stands in for it.

OpenRouter's models think as long as they like unless told: its calls carry reasoning effort "low" unless the call
says otherwise. NVIDIA's Nemotron can spend a whole answer thinking, so its default is "none".

Every call is one line in calls_log, without prompt text: scope, purpose, model, tokens in and out, cost at list price
(prices.yaml; unknown models are marked unpriced, never guessed), what the provider says it billed (OpenRouter only),
latency, outcome. ``usage_of(scope)`` is the sum of a scope's calls, so the figures add up. Prompts and answers go to
a separate, git-ignored io_log for debugging.

Guardrails: a budget per process (BudgetExceeded once spent) and a kill switch (the file named by kill_file, or
kill()). Both stop every call, with no stand-in.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from opagent import logs
from opagent.config import MODEL_ROLES

GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
# a provider's strict decoding may refuse a big schema: only that call goes as JSON mode instead
GRAMMAR_TOO_BIG = re.compile(r"grammar is too large|simplify your (?:tool )?schema|schema is too (?:large|complex)", re.I)

# What a call belongs to (a run step, an agent, a prospect: the caller chooses). Tasks started inside inherit it.
SCOPE: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_scope", default=None)


@contextmanager
def scope(name: str) -> Iterator[str]:
    """Every model call inside is added to this scope's usage."""
    token = SCOPE.set(name)
    try:
        yield name
    finally:
        SCOPE.reset(token)


class ModelError(RuntimeError):
    """A model call failed after its retries, or its answer was unusable."""


class BudgetExceeded(ModelError):
    """The model budget is spent: no more calls."""


class Killed(ModelError):
    """The kill switch is on: no more calls."""


@dataclass(frozen=True)
class Endpoint:
    name: str
    base_url: str
    api_key: str = field(repr=False)
    rpm: int = 0  # client-side pace, requests per minute; 0 = none
    reasoning_object: bool = False  # sends reasoning as {"effort": ...} (OpenRouter), not reasoning_effort
    reasoning_default: str | None = None  # the effort a call gets when it names none


@dataclass
class Reply:
    text: str
    data: Any  # the parsed JSON when a schema was asked for, else None
    model: str
    endpoint: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    billed_usd: float | None
    latency_s: float
    priced: bool = True
    cut_off: bool = False  # the text stopped at max_tokens: never send it to a prospect as it is


def endpoints_from_env(env: dict[str, str]) -> dict[str, Endpoint]:
    """The providers we hold a key for."""
    out: dict[str, Endpoint] = {}
    if env.get("GEMINI_API_KEY"):
        out["gemini"] = Endpoint("gemini", GEMINI_OPENAI_URL, env["GEMINI_API_KEY"],
                                 rpm=int(env.get("GEMINI_RPM") or "14"))
    if env.get("NVIDIA_API_KEY"):
        out["nvidia"] = Endpoint("nvidia", NVIDIA_URL, env["NVIDIA_API_KEY"],
                                 rpm=int(env.get("NVIDIA_RPM") or "35"), reasoning_default="none")
    if env.get("OPENROUTER_API_KEY"):
        out["openrouter"] = Endpoint("openrouter", OPENROUTER_URL, env["OPENROUTER_API_KEY"],
                                     rpm=int(env.get("OPENROUTER_RPM") or "60"), reasoning_object=True,
                                     reasoning_default="low")
    for ep in out.values():
        logs.remember_secret(ep.api_key)
    return out


def less_thinking(reasoning: str | None) -> str:
    """The effort for a retry after a model spent all its room thinking: low, then none."""
    return "none" if reasoning in ("low", "minimal", "none") else "low"


def failover_worth(exc: Exception) -> bool:
    """A model that gave up (overloaded, down, rate limited, unusable answers) may be stood in for; a spent
    budget or the kill switch stops every model."""
    return not isinstance(exc, (BudgetExceeded, Killed))


# -- JSON answers -------------------------------------------------------------------------------------

def parse_json(text: str) -> Any:
    """The first JSON value in a model's text (code fences and chatter around it are ignored)."""
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    for i, ch in enumerate(t):
        if ch in "{[":
            try:
                value, _ = json.JSONDecoder().raw_decode(t[i:])
                return value
            except ValueError:
                continue
    raise ValueError("no JSON value in the answer")


def fit_list(data: Any, schema: dict[str, Any] | None) -> Any:
    """A bare list where the schema wants {"cases": [...]} (its one array field) is that field (seen in
    Week 2 from Gemini; asking again did not change it). The same for one entry of that field without the object around it, and a stray piece
    of text between the entries is left out (both from Nemotron, 13 of 15 times). The entries themselves are never changed."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return data
    if isinstance(data, dict):
        fields = schema.get("properties") or {}
        lists = [k for k, v in fields.items() if v.get("type") == "array" and (v.get("items") or {}).get("type") == "object"]
        if len(lists) != 1:
            return data
        key, missing = lists[0], [k for k in schema.get("required") or [] if k not in data]
        if key in missing and not set(data) & set(fields) and all(k == key or fields[k].get("type") == "string" for k in missing) \
                and not schema_errors(data, fields[key]["items"]):
            return {**{k: "" for k in missing}, key: [data]}
        if isinstance(data.get(key), list) and (whole := [x for x in data[key] if not isinstance(x, str)]):
            return {**data, key: whole}
        return data
    if not isinstance(data, list):
        return data
    arrays = [k for k, v in (schema.get("properties") or {}).items() if isinstance(v, dict) and v.get("type") == "array"]
    others = [k for k in schema.get("required") or [] if k not in arrays]
    return {arrays[0]: data} if len(arrays) == 1 and not others else data


def schema_errors(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """A small JSON-schema check (type, required, properties, items, enum): enough to refuse a bad answer."""
    errs: list[str] = []
    typ = schema.get("type")
    types = typ if isinstance(typ, list) else [typ] if typ else []
    checks = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
              "string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
              "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
              "null": lambda v: v is None}
    if types and not any(checks.get(t, lambda v: True)(value) for t in types):
        return [f"{path}: expected {typ}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errs.append(f"{path}: missing {req!r}")
        for k, sub in (schema.get("properties") or {}).items():
            if k in value and isinstance(sub, dict):
                errs += schema_errors(value[k], sub, f"{path}.{k}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            errs += schema_errors(item, schema["items"], f"{path}[{i}]")
    return errs


def _wrap(schema: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """APIs want an object at the top of a JSON schema; wrap anything else as {"value": ...}."""
    if schema.get("type") == "object":
        return schema, False
    return {"type": "object", "properties": {"value": schema}, "required": ["value"]}, True


# -- the hub ------------------------------------------------------------------------------------------

class ModelHub:
    def __init__(self, calls_log: Path | None = None, io_log: Path | None = None, *,
                 kill_file: Path | None = None, prices_path: Path | None = None,
                 env: dict[str, str] | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 max_attempts: int = 6, max_wait_s: float = 240.0, timeout_s: float = 120.0,
                 budget_usd: float | None = None) -> None:
        self.calls_log, self.io_log, self.kill_file = calls_log, io_log, kill_file
        self.env = dict(os.environ if env is None else env)
        prices = (prices_path or Path(__file__).with_name("prices.yaml")).read_text(encoding="utf-8")
        self.prices: list[dict[str, Any]] = yaml.safe_load(prices)["models"]
        self.http = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(timeout_s, connect=15.0))
        self.max_attempts, self.max_wait_s = max_attempts, max_wait_s
        self.endpoints = endpoints_from_env(self.env)
        self.budget = float(self.env["MODEL_BUDGET_USD"]) if self.env.get("MODEL_BUDGET_USD") else budget_usd
        self.spent = 0.0  # at list price, by this process
        self.killed_reason: str | None = None
        self._pace: dict[str, list[float]] = {}
        self._pace_locks: dict[str, asyncio.Lock] = {}
        self._quirks: dict[str, set[str]] = {}  # model -> things its API refused (json_schema, temperature ...)
        self._effort: dict[str, str] = {}  # model -> the effort it answers at, learnt from a cut-off while thinking
        self.usage: dict[str, dict[str, Any]] = {}

    def price(self, model_id: str) -> tuple[float, float] | None:
        """USD per 1M tokens (in, out) at list price, or None when we hold no published price for it."""
        for p in self.prices:
            if re.search(p["match"], model_id, re.I):
                return float(p["input"]), float(p["output"])
        return None

    def models_for(self, role_or_model: str) -> list[tuple[Endpoint, str]]:
        """The models that may answer, first choice first; providers we hold no key for are left out."""
        if role_or_model in MODEL_ROLES:
            override = self.env.get(f"MODEL_{role_or_model.upper()}", "")
            names = [m.strip() for m in override.split(",") if m.strip()] or list(MODEL_ROLES[role_or_model])
        elif ":" in role_or_model:
            names = [role_or_model]
        else:
            raise ModelError(f"unknown role {role_or_model!r} (roles: {', '.join(MODEL_ROLES)}; or provider:model)")
        out = []
        for name in names:
            provider, _, model = name.partition(":")
            if provider in self.endpoints and model:
                out.append((self.endpoints[provider], model))
        if not out:
            raise ModelError(f"no key for any of {names}")
        return out

    # -- guardrails -----------------------------------------------------------------------------
    def kill(self, reason: str = "kill switch") -> None:
        self.killed_reason = reason

    def _check_guards(self) -> None:
        if self.killed_reason:
            raise Killed(self.killed_reason)
        if self.kill_file is not None and self.kill_file.exists():
            raise Killed(f"kill switch file {self.kill_file.name} is present")
        if self.budget is not None and self.spent >= self.budget:
            raise BudgetExceeded(f"model budget spent: ${self.spent:.4f} of ${self.budget:.2f}")

    def _pace_delay(self, ep: Endpoint) -> float:
        """Seconds until this provider may be called again."""
        window = [t for t in self._pace.get(ep.name, []) if time.monotonic() - t < 60]
        return 60 - (time.monotonic() - window[0]) if ep.rpm > 0 and len(window) >= ep.rpm else 0.0

    async def _pace_wait(self, ep: Endpoint) -> None:
        if ep.rpm <= 0:
            return
        lock = self._pace_locks.setdefault(ep.name, asyncio.Lock())
        async with lock:
            window = self._pace.setdefault(ep.name, [])
            now = time.monotonic()
            window[:] = [t for t in window if now - t < 60]
            if len(window) >= ep.rpm:
                await asyncio.sleep(60 - (now - window[0]) + 0.05)
            window.append(time.monotonic())

    # -- the call -------------------------------------------------------------------------------
    async def chat(self, role_or_model: str, messages: list[dict[str, Any]] | str, *, system: str | None = None,
                   schema: dict[str, Any] | None = None, temperature: float = 0.0, max_tokens: int = 4096,
                   reasoning: str | None = None, purpose: str = "", loose_schema: bool = False) -> Reply:
        """One answer from one model. With ``schema``, the answer is JSON checked against it (Reply.data).

        ``loose_schema``: the schema has open parts (objects whose keys the model chooses). Strict structured output
        writes only declared keys, so the API gets JSON mode with the schema in the prompt instead; the answer is still
        checked against the schema.

        ``reasoning`` ("none", "low", "medium", "high") is how long the model may think; None means the
        provider's default here. An API that refuses the field is sent the call again without it.

        An answer cut off before any text (finish_reason "length") is recorded with the tokens it used, then
        asked again with 4x the room (up to 16,384), so cost figures still add up.
        """
        self._check_guards()
        kw = dict(system=system, schema=schema, temperature=temperature, max_tokens=max_tokens, reasoning=reasoning,
                  purpose=purpose, loose_schema=loose_schema)
        chain = self.models_for(role_or_model)
        for i, (ep, model) in enumerate(chain):
            if i + 1 < len(chain) and self._pace_delay(ep) > 4 > self._pace_delay(chain[i + 1][0]):
                self._log({"event": "failover", "role": role_or_model, "from": model, "to": chain[i + 1][1], "purpose": purpose,
                           "error": "its calls for this minute are used up"})
                continue
            try:
                return await self._chat_on(ep, model, messages, **kw)
            except (BudgetExceeded, Killed):  # these stop every model
                raise
            except ModelError as exc:
                if i + 1 == len(chain):
                    raise
                self._log({"event": "failover", "role": role_or_model, "from": model, "to": chain[i + 1][1],
                           "purpose": purpose, "error": str(exc)[:300]})
        raise AssertionError("unreachable")

    async def _chat_on(self, ep: Endpoint, model: str, messages: list[dict[str, Any]] | str, *,
                       system: str | None, schema: dict[str, Any] | None, temperature: float, max_tokens: int,
                       reasoning: str | None, purpose: str, loose_schema: bool = False) -> Reply:
        msgs = [{"role": "user", "content": messages}] if isinstance(messages, str) else list(messages)
        json_tries, cut_tries = (2 if schema else 1), 2
        if reasoning is None and model in self._effort:  # it thought its whole room away before: start lower
            reasoning = self._effort[model]
        while True:
            started = time.monotonic()
            try:
                text, data, tin, tout, billed, finish = await self._send(ep, model, msgs, system, schema, temperature,
                                                                          max_tokens, reasoning, loose_schema)
            except ModelError as exc:
                self._record(ep, model, purpose, 0, 0, None, time.monotonic() - started, False, str(exc), msgs, None)
                raise
            latency = time.monotonic() - started
            if finish == "content_filter":
                # asking this model the same thing again draws the same refusal: let the next model try
                problem = f"refused by the provider's content filter after {tout} tokens (finish_reason content_filter)"
                self._record(ep, model, purpose, tin, tout, billed, latency, False, problem, msgs, text or None)
                raise ModelError(f"{model}: {problem}")
            if finish == "length" and data is None and (not text.strip() or schema is not None):
                # cut off before any answer, or partway through the JSON: more room and less thinking, not the
                # same call again
                what = "before any answer" if not text.strip() else "partway through the JSON answer"
                self._record(ep, model, purpose, tin, tout, billed, latency, False,
                             f"cut off at max_tokens={max_tokens} {what}", msgs, None)
                cut_tries -= 1
                if cut_tries < 0 or max_tokens >= 16384:
                    raise ModelError(f"{model}: no answer within {max_tokens} tokens (finish_reason length)")
                max_tokens = min(16384, max_tokens * 4)
                reasoning = less_thinking(reasoning or ep.reasoning_default)  # it spent the room thinking
                self._effort[model] = reasoning  # and its next calls start there
                continue
            problem = None
            if schema is not None:
                if data is None:
                    try:
                        data = parse_json(text)
                    except ValueError as exc:
                        problem = f"bad json: {exc}"
                if problem is None:
                    data = fit_list(data, schema)
                    errs = schema_errors(data, schema)
                    problem = f"schema: {'; '.join(errs[:4])}" if errs else None
            reply = self._record(ep, model, purpose, tin, tout, billed, latency, problem is None, problem, msgs,
                                 text if data is None else data)
            if problem is None:
                return Reply(text=text, data=data, model=model, endpoint=ep.name, tokens_in=tin,
                             tokens_out=tout, cost_usd=reply["cost_usd"], billed_usd=billed, latency_s=round(latency, 3),
                             priced=reply["priced"], cut_off=finish == "length")
            json_tries -= 1
            if json_tries <= 0:
                raise ModelError(problem)
            msgs = msgs + [{"role": "assistant", "content": text or json.dumps(data)},
                           {"role": "user", "content": f"That answer was not usable ({problem}). Answer again with only "
                                                       "JSON that matches the schema."}]

    async def _send(self, ep: Endpoint, model: str, msgs: list[dict[str, Any]], system: str | None,
                    schema: dict[str, Any] | None, temperature: float, max_tokens: int, reasoning: str | None = None,
                    loose_schema: bool = False) -> tuple[str, Any, int, int, float | None, str | None]:
        quirks = self._quirks.setdefault(model, set())
        deadline = time.monotonic() + self.max_wait_s
        attempt = 0
        while True:
            attempt += 1
            self._check_guards()
            await self._pace_wait(ep)
            sent = set(quirks)  # what this request was built with (another call may learn a quirk meanwhile)
            body = self._openai_body(model, msgs, system, schema, temperature, max_tokens, quirks,
                                     reasoning or ep.reasoning_default, ep.reasoning_object, loose_schema)
            try:
                r = await self.http.post(ep.base_url + "/chat/completions", json=body,
                                         headers={"authorization": f"Bearer {ep.api_key}"})
            except httpx.HTTPError as exc:
                err, retry_after = f"{type(exc).__name__}: {exc}", None
            else:
                if r.status_code == 200:
                    try:
                        return self._parse(r.json(), schema)
                    except (ValueError, KeyError, TypeError, IndexError) as exc:
                        raise ModelError(f"unreadable answer from {ep.name}: {exc}") from exc
                text = r.text[:600]
                if r.status_code == 400 and schema is not None and not loose_schema \
                        and GRAMMAR_TOO_BIG.search(text):
                    loose_schema = True  # the schema goes in the prompt for this call; the model keeps strict mode
                    attempt -= 1
                    continue
                if r.status_code == 400 and self._learn_quirk(text, quirks, schema is not None, sent):
                    attempt -= 1  # the API refused a parameter: send again without it (each quirk is learnt once)
                    continue
                if r.status_code not in RETRY_STATUS:
                    raise ModelError(f"{ep.name} {model}: HTTP {r.status_code}: {text}")
                err = f"HTTP {r.status_code}: {text}"
                retry_after = r.headers.get("retry-after")
            wait = min(60.0, float(retry_after) if retry_after and retry_after.replace(".", "").isdigit()
                       else 1.5 * 2 ** (attempt - 1))
            if attempt >= self.max_attempts or time.monotonic() + wait > deadline:
                raise ModelError(f"{ep.name} {model}: gave up after {attempt} attempts: {err}")
            await asyncio.sleep(wait)

    @staticmethod
    def _learn_quirk(text: str, quirks: set[str], wants_json: bool, sent: set[str] | None = None) -> bool:
        """True when the refusal names a parameter this request still carried: send again without it. A quirk that
        a concurrent call learned after this request left counts too (the request was built before it)."""
        t = text.lower()
        sent = quirks if sent is None else sent
        for name, pat in [("no_reasoning_effort", r"reasoning_effort|reasoning effort|\"reasoning\"|reasoning\.|"
                                                 r"reasoning (?:is )?not supported|unsupported.{0,30}reasoning"),
                          ("no_temperature", r"temperature"), ("max_completion_tokens", r"max_tokens"),
                          ("no_json_schema", r"json_schema|response_format|response_schema|output_config|"
                                             r"format\.schema|schema.{0,40}not supported"),
                          ("no_json_object", r"json_object")]:
            if name in sent or not re.search(pat, t):
                continue
            if name.startswith("no_json") and not wants_json:
                continue
            if name == "no_json_object" and "no_json_schema" not in sent:
                continue
            quirks.add(name)
            return True
        return False

    def _openai_body(self, model: str, msgs: list[dict[str, Any]], system: str | None, schema: dict[str, Any] | None,
                     temperature: float, max_tokens: int, quirks: set[str], reasoning: str | None = None,
                     reasoning_object: bool = False, loose_schema: bool = False) -> dict[str, Any]:
        sys_text = system or ""
        body: dict[str, Any] = {"model": model}
        if reasoning and "no_reasoning_effort" not in quirks:
            if reasoning_object:
                body["reasoning"] = {"enabled": False} if reasoning == "none" else {"effort": reasoning}
            else:
                body["reasoning_effort"] = reasoning
        if schema is not None:
            wrapped, _ = _wrap(schema)
            if "no_json_schema" not in quirks and not loose_schema:
                body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": wrapped}}
            elif "no_json_object" not in quirks:
                body["response_format"] = {"type": "json_object"}
                sys_text += "\n\nAnswer with only a JSON object matching this schema:\n" + json.dumps(wrapped)
            else:
                sys_text += "\n\nAnswer with only a JSON object matching this schema:\n" + json.dumps(wrapped)
        body["messages"] = ([{"role": "system", "content": sys_text.strip()}] if sys_text.strip() else []) + msgs
        body["max_completion_tokens" if "max_completion_tokens" in quirks else "max_tokens"] = max_tokens
        if "no_temperature" not in quirks:
            body["temperature"] = temperature
        return body

    @staticmethod
    def _parse(j: dict[str, Any], schema: dict[str, Any] | None
               ) -> tuple[str, Any, int, int, float | None, str | None]:
        data: Any = None
        choice = j["choices"][0]
        msg = choice["message"]
        text = msg.get("content") or ""
        if isinstance(text, list):  # some servers answer content parts
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        usage = j.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        finish = choice.get("finish_reason")
        text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S).strip()  # thinking shown inline
        if schema is not None and text:
            try:
                data = parse_json(text)
            except ValueError:
                data = None
        if schema is not None and data is not None:
            _, wrapped = _wrap(schema)
            if wrapped and isinstance(data, dict) and "value" in data:
                data = data["value"]
        cost = usage.get("cost")  # OpenRouter's own figure for this call
        billed = float(cost) if isinstance(cost, (int, float)) else None
        return text, data, tin, tout, billed, finish

    # -- the ledger -----------------------------------------------------------------------------
    def _record(self, ep: Endpoint, model: str, purpose: str, tin: int, tout: int, billed: float | None,
                latency: float, ok: bool, error: str | None, msgs: list[dict[str, Any]], answer: Any) -> dict[str, Any]:
        price = self.price(model)
        cost = round((tin * price[0] + tout * price[1]) / 1_000_000, 8) if price else 0.0
        self.spent += cost
        name = SCOPE.get()
        rec = {"event": "call", "scope": name, "purpose": purpose, "endpoint": ep.name, "model": model,
               "tokens_in": tin, "tokens_out": tout, "cost_usd": cost, "billed_usd": billed,
               "priced": price is not None, "latency_s": round(latency, 3), "ok": ok,
               "error": (error or "")[:300] or None}
        if name:
            u = self.usage.setdefault(name, self._no_usage())
            u["calls"] += 1
            u["tokens_in"] += tin
            u["tokens_out"] += tout
            u["cost_usd"] = round(u["cost_usd"] + cost, 8)
            u["unpriced_calls"] += 0 if price else 1
            u["failed_calls"] += 0 if ok else 1
            if model not in u["models"]:
                u["models"].append(model)
        self._log(rec)
        if self.io_log is not None:
            logs.append(self.io_log, {"scope": name, "model": model, "purpose": purpose, "messages": msgs,
                                      "answer": answer, "error": error})
        return rec

    @staticmethod
    def _no_usage() -> dict[str, Any]:
        return {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "models": [], "unpriced_calls": 0,
                "failed_calls": 0}

    def usage_of(self, name: str) -> dict[str, Any]:
        """The sum of one scope's calls in this process."""
        return dict(self.usage.get(name) or self._no_usage())

    def _log(self, rec: dict[str, Any]) -> None:
        if self.calls_log is not None:
            logs.append(self.calls_log, rec)

    async def aclose(self) -> None:
        await self.http.aclose()
