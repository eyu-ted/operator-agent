# operator-agent

An agent system that sells and runs a small service for its owner: it finds teams, writes to them, books calls and
places pilot orders, inside limits the owner sets. Week 3 project. **In progress:** it works the Sim Hours practice market and our
own four-week market with real models. Every run, its scores and what we fixed after it: `docs/RUNS.md`. What failed, before and after each fix: `FAILURES.md`.
Results of the evals: `evals/SUMMARY.md`.

## How it works

1. An event arrives (a mail, a price change by the owner, the clock moving on). It is **saved before it is acknowledged**,
   together with any opt-out or new price in it.
2. The agents whose record names that event start. An agent is a YAML record: role, tools, limits. One loop runs them all.
3. The model proposes actions. It never writes a price or a claim, only tags such as `{price:pilot}`.
4. Every action takes one path, `gate.py`: kill switch, who asked, opt-out, already done, the owner's policy, price and claim
   guard, send, record. No other module can write to the outside; a test reads the source to check that.
5. Anything the agents may not or cannot do goes to the owner, with the reason.

In a market it was sent into, none of our own business is loaded. It reads the owner's pages, asks the owner's people for the rules
nobody wrote down, and keeps only what can be found word for word in the source. What is not stated stays unknown.

For our own business, prices, claims, rules and agents live in `registry/`. A new product is a new YAML file. A claim must quote a file of the
delivery harness at a fixed commit, or it does not load.

## Install and test

Python 3.12, from this folder (Git Bash; in PowerShell use `.venv\Scripts\python`):

```
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
cp .env.example .env            # only if .env does not exist yet; then fill it in
.venv/Scripts/python -m pytest -q                 # offline, no keys needed
.venv/Scripts/python scripts/check_keys.py        # one tiny live call per model provider
```

The package is `opagent`, not `operator`, because `operator` is a Python standard library module.

## Run

```
.venv/Scripts/python -m opagent --mode agents     # the agent system in a Sim Hours run; ends by itself when the run ends
.venv/Scripts/python scripts/rehearse.py           # a whole made-up market with traps and real models: about 7 minutes, $0.05
.venv/Scripts/python scripts/rehearse.py --script market/rehearsal-large.yaml   # the larger one: 6 companies, 15 buyers, a crash in the middle
.venv/Scripts/python scripts/sales_run.py --offline   # our own four-week market with fixed answers: no network, no cost, about a minute
.venv/Scripts/python scripts/sales_run.py --budget 0.20 --publish NAME   # the same with real models: about 12 minutes, $0.11
.venv/Scripts/python scripts/pin_evidence.py       # after a change to a claim: copy its quotes from the delivery harness
.venv/Scripts/python -m opagent --mode probe      # answer Sim Hours over the relay; ends by itself when the run ends
.venv/Scripts/python -m opagent --stop            # the owner's kill switch, also while it runs
.venv/Scripts/python -m opagent --resume          # and its release
```

**One decision is the owner's:** when a price rises after a buyer said yes to the old one, `price_rise_after_yes` in `registry/owners/owner.yaml`
says what happens. `ask_buyer` (now): the buyer hears the new price, and the order goes in after their next yes; without an answer for five
days the owner gets the lead. `order_and_tell`: the order goes in at the new price at once. The setting also holds in a Sim Hours market.
What to do before a graded run: the checklist in `handoff/PHASE-4.md`.

## Our own market

`scripts/sales_run.py` plays four weeks of selling in a market that exists only on this PC: 32 made-up teams (`market/teams.yaml`), and an owner
who approves, refuses, edits, raises the price, adds a rule and pulls the kill switch (`market/owner_script.yaml`). Agents, gate, guard and registry are the ones
used on Sim Hours. Only the calls to the models leave the PC. The script kills the process in the middle of a send on day 5 and starts it again;
after a power cut the same command with the same `--out` goes on where it was.

`--publish NAME` copies the run to `traces/NAME/` (every step, every mail, `result.json`) and `memory/NAME/` (the memory at the end of each week, with what was
replaced and forgotten), and stops if one of the files holds a key, a local path or a user name. What is there now is a **rehearsal**. The final run comes later, on frozen code.

A file `data/STOP` ends the process cleanly. A second start is refused while one is running.

## Evals

Each case names its source: the owner's rules, steps of our sales month, teams of our market, a fault a rehearsal showed, and the three interim scenarios. In a **model** case
real models write and sort. In a **fixed** case the same fixed answers are used on every version, so repeats prove little there. Every trial is a file in `evals/results/<version>/`.

```
.venv/Scripts/python evals/run.py --version current --as p6                # all cases, three times, on the code as it is: about 5 minutes, $0.05
.venv/Scripts/python evals/run.py --version current --as try --kind fixed  # only the cases without a model: seconds, no network, no cost
.venv/Scripts/python evals/run.py --version p5,month2 --cases polite-no    # older versions, made again from git and evals/baselines/
.venv/Scripts/python evals/run.py --version single-agent --kind model      # one agent with every tool instead of five
.venv/Scripts/python evals/run.py --version current --as p6 --void         # play again only trials in which no model answered (network down)
.venv/Scripts/python evals/report.py --now p6                              # writes evals/SUMMARY.md and FAILURES.md from the result files
```

`evals/baselines/` holds the versions with a fault. `month2.patch` gives the code the sales month ran on. The other three are **deliberate baselines**: one interim fault put into
our code on purpose, to see that the case finds it. We never sold with them.

| File | Does |
|---|---|
| `opagent/frontdoor.py` | the operator contract's five tools; hands sessions and events to a `SessionHandler` |
| `opagent/probe.py` | the `SessionHandler` that only reads and records |
| `opagent/session.py` | the `SessionHandler` that runs the agent system, also after a restart |
| `opagent/triggers.py` | what starts work: events, due follow-ups, the heartbeat. Virtual time only |
| `opagent/executor.py` | the one loop that runs every agent, with checkpoints and budgets |
| `opagent/context.py` | what an agent reads: chosen parts, a size limit, prospects' words marked as quotes |
| `opagent/gate.py` | the only path to the outside; each action happens once |
| `opagent/policy.py` | kinds of action, their tier, and the owner's numbers |
| `opagent/guard.py` | fills in prices and claims at the moment of sending; refuses money, discounts and promises in free text |
| `opagent/registry.py`, `evidence.py` | loads and checks the entries, keeps every version; checks claims against their files |
| `opagent/memory.py`, `pipeline.py` | notes and promises by scope; leads, people, opt-outs |
| `opagent/plans.py`, `registry/approaches/` | follow-up plans: a forecast before, a score after; the score moves the next forecast and the choice |
| `opagent/services/sandbox.py`, `services/offline.py` | our own market behind the same interface; fixed answers instead of models |
| `opagent/salesreport.py` | counts the result from the market's own record, checks it, writes `memory/`, publishes |
| `opagent/market.py` | the start in an unknown market: owner, products, claims and rules from pages and people |
| `opagent/reader.py` | reading with a model, kept only when the quote and the numbers are in the source |
| `opagent/services/simhours.py` | the Sim Hours market behind `services/base.py`; the only file with its tool names |
| `opagent/services/rehearsal.py`, `market/rehearsal*.yaml` | the made-up market, its two scripts and the checks at the end |
| `opagent/trace.py` | one line per step |
| `evals/cases.py`, `world.py` | the cases; the small market each one plays in, and the rules checked in all of them |
| `evals/run.py`, `drive.py`, `single.py` | makes a version, plays the cases on it, saves each trial; makes the version with one agent |
| `evals/report.py` | counts the result files and writes the two reports |
| `opagent/doorkey.py` | the run's door token, encrypted for this Windows user, deleted at the end of the run |
| `opagent/services/` | the interface to the outside (`base.py`) and a fake market for tests (`fake.py`) |
| `opagent/store.py` | SQLite: everything that must survive a crash |
| `opagent/lock.py` | one harness at a time |

## Credits

Copied from **halden-factory** (our own Week 2 repo, `delivery-harness/factory/`) and adapted. Each file's first lines
say what changed.

| File here | From | Does |
|---|---|---|
| `opagent/relay.py` | `relay.py` | takes work from the Sim Hours inbox, answers each message once |
| `opagent/world.py` | `world.py` | MCP client for the relay and the world's tools, with retries |
| `opagent/models.py` | `models.py` | model roles, stand-ins, budget, cost ledger |
| `opagent/prices.yaml` | `prices.yaml` | list prices with sources |
| `opagent/config.py` | `config.py` | settings and `.env` |
| `opagent/logs.py` | `logs.py` | JSONL logs without secrets |
| `opagent/toolargs.py` | `toolargs.py` | fills a tool's arguments from its schema |
| `opagent/awake.py` | `awake.py` | stops the PC sleeping during a run |

`tests/test_relay.py`, `test_models.py` and `test_toolargs_awake.py` started from the Week 2 tests of those files.

Libraries: [httpx](https://www.python-httpx.org) (HTTP), [PyYAML](https://pyyaml.org) (YAML),
[jsonschema](https://python-jsonschema.readthedocs.io) (registry checks; 4.17.3, the last line without a compiled part,
which Windows blocked on our PC), [pydantic](https://docs.pydantic.dev) (installed, not used yet), [pytest](https://pytest.org) and
[pytest-asyncio](https://github.com/pytest-dev/pytest-asyncio) (tests).
