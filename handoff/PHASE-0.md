# Phase 0 handover: setup

Fri 25 Dec 2026, 07:20 UTC. **Gate: passed.** Nothing is committed. No Sim Hours tool or run was used.

## 1. What exists

| File | What it is |
|---|---|
| `opagent/relay.py` | `RelayWorker(handler, url, key, log_path=...)`: inbox loop; each item goes to `await handler.handle(item)`, which returns `{"output": ...}` or `{"error": {"code", "message"}}` |
| `opagent/world.py` | `WorldClient(url, token)`: `list_tools()`, `call(name, args)`; retries outages; raises `WorldError` |
| `opagent/models.py` | `ModelHub().chat(role, text, schema=...)`; `with scope("name"):` then `usage_of("name")` for cost |
| `opagent/config.py` | settings, and `MODEL_ROLES` |
| `opagent/logs.py`, `toolargs.py`, `awake.py`, `prices.yaml` | redacted logs, tool arguments, no idle sleep, list prices |
| `scripts/check_keys.py` | one tiny live call per provider, plus OpenRouter's limit |
| `tests/` | 36 offline tests |
| `.env.example`, `.env`, `.gitignore`, `requirements.txt`, `README.md` | setup. `.env` has all five settings filled; **never rewrite it** |

Run, from `operator-agent/`: `.venv/Scripts/python -m pytest -q` and `.venv/Scripts/python scripts/check_keys.py`.

Roles: `writer` = Haiku 5.5 on OpenRouter, then Gemini. `sorter` = Gemini 3.5 Flash-Lite, then NVIDIA Nemotron 3.5
Lightning. `simulator` = NVIDIA, then Gemini. `MODEL_<ROLE>` in `.env` replaces a list.

## 2. Gate

| Condition | Result | Evidence |
|---|---|---|
| Tests pass | pass | `python -m pytest -q` → `36 passed` |
| Reused modules import | pass | all seven imported in a clean process; `operator` still loads from Python's `Lib` |
| Endpoint key set | pass | both `SIMHOURS_RELAY_*` lines are filled (by the orchestrator); **not tried against the relay** |
| Model keys tested | pass, 3 of 3 | `scripts/check_keys.py`, below; rows in `data/raw/key_check.jsonl` (git-ignored) |
| No secret outside `.env` | pass | compared 9 secret values (this `.env` and Week 2's) with every project file: none found |

| Provider | Model | Tokens in + out | List price | Billed |
|---|---|---|---|---|
| gemini | `gemini-3.5-flash-lite` | 8 + 1 | $0.00000490 | not reported |
| nvidia | `nvidia/nemotron-3.5-lightning-30b-a3b` | 23 + 2 | $0.00000147 | not reported |
| openrouter | `anthropic/claude-haiku-5.5` | 18 + 4 | $0.00000380 | $0.0000038 |

Ledger total: 3 calls, $0.00001017. OpenRouter key limit: **$3 a week, $3 remaining**, $2.68 used this month. Its
account balance is not readable with this key (`/credits` answers 403), so the limit is not proof of credit.

## 3. Decisions the plan did not settle

- **Writer's stand-in is Gemini**, so an OpenRouter outage or a spent limit does not stop a run. The change of model is
  a `failover` line in the ledger. To forbid it, set `MODEL_WRITER` to the one model.
- **Simulator uses NVIDIA first**, to keep Gemini's quota for sorting.
- **Left out of `models.py`:** the Sim Hours model gateway and sandbox. If `start_session` offers metered models, take
  that part from Week 2.
- **Left out of `relay.py`:** `send_webhook` (`run_webhook_send`). `worker.client.call(...)` can still call it.
- **`mcp`, `starlette`, `uvicorn` are not installed:** nothing reused needs them.
- **Fixed in the copies** (Week 2 has these faults; it was not changed): a poller whose session expired never logged in
  again; an outage during login, or a page that is not JSON, was not retried; event streams with CRLF line ends and
  several events failed; secrets inside error text were logged.

## 4. Known problems and things not verified

- **`WorldClient` raises an error for a plain record whose `status` is `failed`, `error`, `busy` or similar.** Checked
  by running it: `{"order_id": "o1", "status": "failed"}` raises, and `busy` is also retried. A delivery order or
  calendar slot could really have that status. Look at real payloads, then narrow `inner_failure`.
- **Answers are kept in memory.** After a restart a repeated message would run again. Pass a saved mapping as
  `answers=` (tested with a dict); Phase 2's store should provide it.
- **A handler that crashes has its error saved as that message's answer**, as in Week 2. Catch errors that may pass.
- **Only `deliver` is acknowledged before the work.** If `start_session` is slow, pass `ack_tools={"deliver",
  "start_session"}`.
- **The model budget counts one process at list price** and resets on restart. The daily cap per agent is Phase 2.
- `Reply.cut_off` is true when text stopped at `max_tokens`: never send it as it is.
- A field called just `key` is hidden in logs. Use another name, such as `idempotency_key`, to keep it readable.
- No lock file against two processes yet (plan section 7).
- The relay loop is tested only against fakes.

## 5. What Phase 1 should do first

1. Read `docs/OPERATOR_CONTRACT_NOTES.md` (written by the orchestrator, not by this phase).
2. Write `opagent/frontdoor.py`: a class with `async handle(item)` that covers the kinds `call`, `health`, `webhook` and
   `probe`, and a `__main__.py` that starts `RelayWorker` with it. In Week 2 a health item without a tool meant
   `describe`, and a probe was answered with `{"output": {"status": 200, "body": {"ok": true, "name": ...}}}`.
3. Ask the orchestrator to run the health check, then the contract check.
