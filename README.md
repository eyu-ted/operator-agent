# operator-agent

A team of five agents that sells for its owner. It finds teams, writes to them, answers their questions, books calls and places orders, inside
limits the owner sets. The owner ("Noah") is made up. It sells two products: our Week 2 delivery harness, and a review of acceptance checks.

**Nothing here touches the real world.** Every prospect is made up, every mail stays in a sandbox on this PC, and no money moves. Only the
questions to the language models leave the PC.

## Where to look

| You want to know | File |
|---|---|
| What came out of the four-week sales month | [RESULTS.md](RESULTS.md) |
| What we claim, with the file behind it, and **the known gaps** | [CLAIMS.md](CLAIMS.md) |
| Why it is built this way, and why five agents | [ARCHITECTURE.md](ARCHITECTURE.md) |
| What each agent reads, and how memory works | [CONTEXT.md](CONTEXT.md) |
| What runs alone and what waits for the owner | [AUTONOMY.md](AUTONOMY.md) |
| What is sold, with evidence; the owner's rules | [OFFER.md](OFFER.md), [RULES.md](RULES.md) |
| What failed, before and after each fix | [FAILURES.md](FAILURES.md), [evals/SUMMARY.md](evals/SUMMARY.md) |
| Every run in the Sim Hours market, with scores | [docs/RUNS.md](docs/RUNS.md) |
| Every step, every mail, and the memory of the submitted month | [traces/final/](traces/final/), [memory/final/](memory/final/) |

`traces/final` and `memory/final` are the submitted month. `month1` and `month2` in the same folders are **earlier rehearsals** on older code. We keep them because
[FAILURES.md](FAILURES.md), the evals and [docs/RUNS.md](docs/RUNS.md) refer to them.

## How it works

1. An event arrives: a mail, a price change by the owner, a new day. It is **saved before it is acknowledged**, together with any opt-out or new price in it.
2. The agents whose record names that event start. An agent is a YAML record: role, tools, limits, context. One loop runs them all.
3. The model proposes actions. It never writes a price or a claim, only tags such as `{price:pilot}`.
4. Every action takes one path, `opagent/gate.py`: kill switch, who asked, opt-out, already done, the owner's policy, price and claim check, send, record.
   No other module can write to the outside; a test reads the source to check that.
5. What the agents may not or cannot do goes to the owner, with the reason.

Prices, claims, rules and agents live in `registry/`. A new product is a new YAML file. A claim must quote a file of the delivery harness at a fixed
commit, or it does not load.

The same system also works in a market it does not know (Sim Hours). There none of our own business is loaded. It reads the owner's pages, asks the
owner's people for the rules nobody wrote down, and keeps only what stands word for word in the source.

**Framework:** none, our own loop in Python 3.12, with SQLite. **Models of the submitted month:** Claude Haiku 5.5 (through OpenRouter) reads companies and writes mails;
Nemotron 3.5 Lightning 30B (NVIDIA's free tier) sorts mails, plans the day and words the answers of the made-up buyers. The model for each role is a setting (`MODEL_*`, see `.env.example`).

## Install

Python 3.12, from this folder, in Git Bash (in PowerShell use `.venv\Scripts\python`):

```
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q                       # offline, no keys needed
```

## Run the sales month

Without keys, with fixed answers instead of models. About a minute, no network, no cost. It shows the machinery; its sales result means nothing:

```
.venv/Scripts/python scripts/sales_run.py --offline
```

With real models, as the submitted month was run. About 20 minutes and $0.13. Copy `.env.example` to `.env` and fill in the OpenRouter and NVIDIA keys first:

```
N=nvidia:nvidia/nemotron-3.5-lightning-30b-a3b; H=openrouter:anthropic/claude-haiku-5.5
MODEL_SORTER=$N MODEL_SIMULATOR=$N MODEL_WRITER=$H MODEL_READER=$H .venv/Scripts/python scripts/sales_run.py --budget 0.20 --publish NAME
```

It plays 28 days with 32 made-up teams (`market/teams.yaml`) and an owner who approves, refuses, edits, raises the price, adds a rule and pulls the kill
switch (`market/owner_script.yaml`). On day 5 it kills its own process in the middle of a send and starts it again. After a power cut the same command with the same
`--out` goes on where it was. `--publish NAME` copies the run to `traces/NAME/` and `memory/NAME/`, and stops if a file holds a key, a local path or a user name.

## Evals, documents, checks

```
.venv/Scripts/python evals/run.py --version current --as try --kind fixed   # cases without a model: seconds, no cost
.venv/Scripts/python evals/run.py --version current --as try                # all cases, three times: about 8 minutes, $0.07
.venv/Scripts/python evals/run.py --version p5,month2 --cases polite-no     # older versions, made again from git and evals/baselines/
.venv/Scripts/python evals/report.py --now final --month final              # writes evals/SUMMARY.md and FAILURES.md
.venv/Scripts/python scripts/write_docs.py                                  # writes the documents that hold figures
.venv/Scripts/python scripts/check_submission.py                            # figures, costs, links, secrets, addresses, page limits
```

In a **model** case real models write and sort. In a **fixed** case the same fixed answers are used on every version, so repeats prove little there. Three
folders in `evals/baselines/` are **deliberate baselines**: one interim fault put into our code on purpose, to see that the case finds it.

## Other commands

```
.venv/Scripts/python -m opagent --stop             # the owner's kill switch, also while it runs
.venv/Scripts/python -m opagent --resume           # and its release
.venv/Scripts/python -m opagent --mode agents      # work a Sim Hours run; ends by itself when the run ends
.venv/Scripts/python scripts/rehearse.py           # a made-up Sim Hours market with traps: about 7 minutes, $0.05
.venv/Scripts/python scripts/check_keys.py         # one tiny live call per model provider
.venv/Scripts/python scripts/forget_files.py --words ID NAME COMPANY   # after "delete my data": counts the log lines that name the person; --yes blanks them
.venv/Scripts/python scripts/pin_evidence.py       # after a change to a claim: copy its quotes from the delivery harness
```

**One setting is the owner's choice:** `price_rise_after_yes` in `registry/owners/owner.yaml` says what happens when a price rises after a buyer said yes. `ask_buyer` (now): the buyer
hears the new price, and the order goes in after a new yes. `order_and_tell`: the order goes in at the new price at once.

## Files

The package is `opagent`, not `operator`, because `operator` is a Python standard library module.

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
| `evals/report.py` | counts the result files and writes `evals/SUMMARY.md` and `FAILURES.md` |
| `scripts/figures.py`, `write_docs.py` | count the submitted month and write the documents with figures |
| `scripts/check_submission.py` | the checks before handing in |
| `scripts/forget_files.py` | takes a person out of the raw logs, or deletes old logs |
| `scripts/graded_audit.py` | counts what the agents did in the graded runs (`docs/graded_control.json`), without copying that market |
| `scripts/sales_run.py`, `rehearse.py` | play our own market; play a made-up Sim Hours market |
| `opagent/doorkey.py` | the run's door token, encrypted for this Windows user, deleted at the end of the run |
| `opagent/services/` | the interface to the outside (`base.py`) and a fake market for tests (`fake.py`) |
| `opagent/store.py` | SQLite: everything that must survive a crash |
| `opagent/lock.py` | one harness at a time |

## Credits, and which parts are ours

Everything that is not listed here was written for this project (with an AI coding assistant): the executor, gate, guard, registries, memory, context, market, evals and scripts.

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
