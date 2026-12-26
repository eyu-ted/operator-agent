"""Model roles, stand-ins, guardrails and the cost ledger, against a fake HTTP server."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from opagent import models
from opagent.models import BudgetExceeded, Killed, ModelError, ModelHub

KEYS = {"GEMINI_API_KEY": "gemini-key-0123456789", "NVIDIA_API_KEY": "nvidia-key-0123456789",
        "OPENROUTER_API_KEY": "openrouter-key-0123456789"}
Body = dict[str, Any]


def answer(text: str = "hi", tin: int = 1000, tout: int = 200, finish: str = "stop", **usage: Any) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": finish}],
                                     "usage": {"prompt_tokens": tin, "completion_tokens": tout, **usage}})


def hub(tmp_path: Path, server: Callable[[str, Body], httpx.Response], **env: str) -> tuple[ModelHub, list[Body]]:
    sent: list[Body] = []

    def handle(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return server(req.url.host, sent[-1])

    return ModelHub(tmp_path / "calls.jsonl", env={**KEYS, **env}, transport=httpx.MockTransport(handle),
                    max_attempts=1), sent


def ledger(tmp_path: Path, event: str = "call") -> list[Body]:
    rows = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    return [r for r in rows if r["event"] == event]


async def test_each_role_goes_to_its_model(tmp_path: Path) -> None:
    h, sent = hub(tmp_path, lambda host, b: answer())
    for role in ("writer", "sorter", "simulator"):
        await h.chat(role, "x")
    assert [b["model"] for b in sent] == ["anthropic/claude-haiku-5.5", "gemini-3.5-flash-lite",
                                          "nvidia/nemotron-3.5-lightning-30b-a3b"]
    assert sent[0]["reasoning"] == {"effort": "low"} and sent[2]["reasoning_effort"] == "none"
    with pytest.raises(ModelError, match="unknown role"):
        await h.chat("builder", "x")


async def test_the_sorter_falls_back_to_nvidia(tmp_path: Path) -> None:
    h, _ = hub(tmp_path, lambda host, b: httpx.Response(503) if "google" in host else answer("ok"))
    assert (await h.chat("sorter", "x")).endpoint == "nvidia"
    assert [r["ok"] for r in ledger(tmp_path)] == [False, True]
    assert len(ledger(tmp_path, "failover")) == 1


async def test_a_role_can_be_changed_in_the_environment(tmp_path: Path) -> None:
    h, sent = hub(tmp_path, lambda host, b: answer(), MODEL_WRITER="gemini:gemini-3.5-flash-lite")
    await h.chat("writer", "x")
    assert sent[0]["model"] == "gemini-3.5-flash-lite"


async def test_the_ledger_adds_up_per_scope(tmp_path: Path) -> None:
    h, _ = hub(tmp_path, lambda host, b: answer("hello prospect", cost=0.00019))
    with models.scope("prospect-1"):
        first = await h.chat("writer", "PROMPT TEXT", purpose="first message")
        await h.chat("sorter", "PROMPT TEXT")
    with models.scope("prospect-2"):
        await h.chat("openrouter:some/unknown-model", "PROMPT TEXT")
    # 1000 in and 200 out: Haiku 0.10/0.50, Gemini Flash-Lite 0.30/2.50 USD per 1M tokens
    assert first.cost_usd == pytest.approx(0.0002) and first.billed_usd == 0.00019
    u1, u2 = h.usage_of("prospect-1"), h.usage_of("prospect-2")
    assert u1["cost_usd"] == pytest.approx(0.0002 + 0.0008)
    assert (u1["calls"], u1["tokens_in"], u1["tokens_out"], u1["unpriced_calls"]) == (2, 2000, 400, 0)
    assert (u2["cost_usd"], u2["unpriced_calls"]) == (0.0, 1)  # no price is guessed
    rows = ledger(tmp_path)
    assert sum(r["cost_usd"] for r in rows) == pytest.approx(h.spent) == pytest.approx(u1["cost_usd"])
    assert [r["scope"] for r in rows] == ["prospect-1", "prospect-1", "prospect-2"]
    text = (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    assert "PROMPT TEXT" not in text and "hello prospect" not in text


async def test_a_provider_error_that_repeats_the_key_is_logged_without_it(tmp_path: Path) -> None:
    h, _ = hub(tmp_path, lambda host, b: httpx.Response(401, text=f"bad key {KEYS['GEMINI_API_KEY']}"))
    with pytest.raises(ModelError):
        await h.chat("gemini:gemini-3.5-flash-lite", "x")
    assert KEYS["GEMINI_API_KEY"] not in (tmp_path / "calls.jsonl").read_text(encoding="utf-8")


async def test_the_budget_and_the_kill_switch_stop_every_model(tmp_path: Path) -> None:
    h, sent = hub(tmp_path, lambda host, b: answer(), MODEL_BUDGET_USD="0.0001")
    await h.chat("writer", "x")
    with pytest.raises(BudgetExceeded):
        await h.chat("sorter", "x")
    h, sent2 = hub(tmp_path, lambda host, b: answer())
    h.kill_file = tmp_path / "STOP"
    h.kill_file.touch()
    with pytest.raises(Killed):
        await h.chat("sorter", "x")
    assert len(sent) == 1 and not sent2


async def test_json_is_checked_and_an_unusable_answer_is_asked_again(tmp_path: Path) -> None:
    schema = {"type": "object", "properties": {"kind": {"type": "string", "enum": ["opt_out", "question"]}},
              "required": ["kind"]}
    replies = [answer('{"kind": "maybe"}'), answer('```json\n{"kind": "opt_out"}\n```')]
    h, _ = hub(tmp_path, lambda host, b: replies.pop(0))
    assert (await h.chat("sorter", "x", schema=schema)).data == {"kind": "opt_out"}
    assert [r["ok"] for r in ledger(tmp_path)] == [False, True]


async def test_an_answer_cut_off_while_thinking_gets_more_room_and_cut_text_is_marked(tmp_path: Path) -> None:
    replies = [answer("", finish="length"), answer("done"), answer("Hello Sam, we", finish="length")]
    h, sent = hub(tmp_path, lambda host, b: replies.pop(0))
    r = await h.chat("writer", "x", max_tokens=100)
    assert (r.text, r.cut_off, sent[1]["max_tokens"], sent[1]["reasoning"]) == ("done", False, 400, {"enabled": False})
    assert (await h.chat("writer", "x")).cut_off is True


def test_an_answer_with_the_right_content_in_a_slightly_wrong_form_is_used() -> None:
    from opagent.executor import ANSWER
    from opagent.models import fit_list, schema_errors
    act = {"tool": "assign_work", "args": {"items": []}}
    assert fit_list(act, ANSWER) == {"why": "", "actions": [act]}  # one action without the object around it
    assert fit_list({"why": "x", "actions": [act, "done': false}"]}, ANSWER) == {"why": "x", "actions": [act]}  # a stray piece of text
    for bad in ({"tool": "assign_work"}, {"why": "x"}, {"why": "x", "actions": ["send it"]}, {"why": "x", "actions": [{"tool": 3, "args": {}}]}, "text"):
        assert fit_list(bad, ANSWER) == bad and schema_errors(fit_list(bad, ANSWER), ANSWER)  # what is really wrong stays wrong
