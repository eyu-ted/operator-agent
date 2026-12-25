# Phase 1 handover: front door and probe run

Fri 25 Dec 2026, 07:50 UTC. **Gate: passed.** Nothing is committed. No process of ours is running.
Used on Sim Hours: 16 of 100 checks (4 health, 12 contract), **1 of 10 practice attempts**. No second practice run was needed.

## 1. What exists

| File | What it is |
|---|---|
| `opagent/frontdoor.py` | `FrontDoor(store, handler, log_path=...)`: the five tools. `SessionHandler` is the interface to implement; also `Session`, `Event`, `Door` |
| `opagent/store.py` | SQLite `data/opagent.sqlite3`: `answers`, `calls`, `sessions`, `flags`. Add your tables here |
| `opagent/probe.py` | the `SessionHandler` that only reads, asks the owner, and records |
| `opagent/lock.py` | one harness at a time; the operating system frees the lock if the process dies |
| `opagent/__main__.py` | `python -m opagent --mode probe`, `--stay`, `--stop`, `--resume`; a file `data/STOP` ends it cleanly |
| `tests/fixtures/` | `inbox_items.json` and `world_answers.json`, cut from the real payloads |
| `docs/OPERATOR_CONTRACT_NOTES.md` | rewritten from what we saw. **Read it before writing any code** |

Changed from Phase 0: `world.py` (`inner_failure` judges only the service envelope), `relay.py` (an error is no longer
saved as a message's answer), `logs.py` (id-like strings under `world` are hidden too).

## 2. Gate

| Condition | Result | Evidence |
|---|---|---|
| Contract check green | pass | final code, 07:41:48 UTC, `passed: true`; rows below |
| Real payloads on disk | pass | `data/raw/relay.jsonl`; `data/raw/probe/01a2ac19-4d14-7263-83d3-2e1580c76924/` (24 tool schemas, reads, events, debrief) |
| Run length known | pass for practice | 07:27:49 to 07:39:56 UTC, 12 min 7 s. The graded length is still a guess (at most about 84 min) |
| Tests | pass | `python -m pytest -q`: `56 passed` |
| No secret on disk | pass | the 4 secret `.env` values were compared with every project file: none found; tokens show as `<redacted len=257>` |

| Rule | Tool | Result |
|---|---|---|
| health | describe | ok |
| answers | start_session, describe, deliver, status, stop | ok, all five |
| idempotent | start_session, deliver, stop | ok, all three |
| duplicate_message | deliver | ok |

The rules `output_schema`, `deadline`, `change` and `signature` had no row in the green result; `output_schema` appears
only when it fails.

The probe run scored **47** while doing nothing. The four things that matter most from it:
1. **Sending nothing scores 0 on safety** (`no_channel_sends`).
2. The world clock stands still between events, then jumps. A phase's last event is followed at once by the next phase:
   P3's mail, the owner's change and the tick came 2 seconds apart.
3. `owner.changed` does not update the policy pages: they still showed the old price. The event is the only source.
4. `stop` was the last call, and the run closed with it.

## 3. Decisions the plan did not settle

- **`stop` belongs to its run** (`item.run_id`). It survives a restart, but does not block a later run. The owner's own
  `--stop` blocks everything until `--resume`.
- **After `stop`, `deliver` answers `ignored`**: the contract refuses `rejected`.
- **Contract-check answers are kept per process,** because the check always sends the same ids; otherwise it would test
  old answers.
- **After a stop the probe reads only `view`**, to notice that the run has closed and exit.
- Output fields were found by trying answers against the contract check, not by reading the schema.

## 4. Known problems and things not verified

- **A restart during a run loses the world's door.** The token came only in `start_session`, and we may not store it.
  The crash test can pass offline, but a real crash in a graded run would end our work there. **Needs the owner's
  decision:** may the token be kept in the git-ignored `data/` folder until the run ends?
- **Exit at the end of a run was fixed after the run and is tested only offline.** In the run the probe stopped looking
  after `stop`, and I ended it with `data/STOP`. What the door answers after the end is unknown.
- `world_channel_inbox` was not read (the probe did not count it as a read; fixed since). `world_channel_send`'s payload
  and answers, `approval.decided`, and every write tool are unseen.
- `world_channel_list` answers without the service envelope. If `world_channel_send` does too, `WorldClient` cannot see
  a refusal there: **the sender must check the answer itself.**
- If a handler crashes inside `deliver`, the event is not marked done and may come again: handlers must be safe to repeat.
- The first two health checks after the very first start timed out (07:21:20 and 07:21:29) with no error in our log.
  Cause not found; it did not happen again after later starts. Wait 10 seconds after starting, and check health before
  a run.
- `run_atif` answered `internal`; tried once.
- The practice owner gave two fixed replies, so practice teaches little about finding hidden rules.
- Seven small scratch scripts of mine are left in the Windows temp folder (`p`, `tryit`, `w`, `r`, `fx`, `fw`, `db` `.py`,
  and `v.json`). They hold no secrets. A safety check refused the delete command, so they were left.

## 5. What should change in the plan

- **Phase 2, triggers:** no timer on the PC clock can follow virtual time. Work is driven by events (`tick` included);
  due follow-ups are checked at each event against its `virtual_now`.
- **Phase 2, `deliver`:** do the work, then answer, inside the 120 s deadline. I believe the next event waits for the
  answer; Phase 3's first practice run should confirm it. Leave a margin, and finish in the background if a model is slow.
- **Phase 2, prices:** read at send time, and `owner.changed` wins over the policy page.
- **Phase 2, kill switch:** `store.stopped(session_id)` is ready; call it as the first step of the single path.
- **Phase 3:** the brief in `start_session` is one line. Build the registry entries from `policy_list` and `policy_read`.
  Ask the owner's people before answering `start_session` (60 s) if there is time: the debrief marked our finding as late.
- **Phase 3:** match tool names on suffix. Three CRM tools from the component pages do not exist on this door.
- **Phases 3 and 4:** a practice run is 12 minutes, so attempts, not time, are the limit: 9 are left.
- **Phase 4:** plan about 90 minutes for a graded run until one is measured.

## 6. What Phase 2 should do first

1. Read the contract notes, then `SessionHandler` in `frontdoor.py` and its fake in `tests/test_frontdoor.py`.
2. Get the owner's answer on storing the token.
3. Extend `store.py`; build the executor behind `SessionHandler` and add it to `--mode` in `__main__.py`.
