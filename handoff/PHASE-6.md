# Phase 6 handover: rehearsals, evals, one agent against several

Sat 26 Dec 2026. **Gate: passed**, with limits: the evals ran on `p6`, and after its last fix (one pattern in `guard.py`) only the case it concerns and the fixed cases ran again (section 3). The last guard fix has
not been rehearsed. No Sim Hours call, no Gemini, no commit. No process of mine runs.
**Since about 08:04 UTC the orchestrator changes `opagent/` again (gate, policy, reader and more). Nothing here was measured on that code:** no rehearsal, no eval, no test run of mine covers it.

## 1. What exists now

- `evals/cases.py`: the cases, each with its source and where it came from (rule number, trace id, team, rehearsal, interim scenario) and its kind. **model**: real models write and sort. **fixed**: the same fixed answers
  on every version, so three repeats prove little there. `evals/world.py`: the small market a case plays in, and five rules checked in every case.
- `evals/run.py`, `drive.py`: make a version again, play the cases on it, save every trial in `evals/results/<version>/`. A folder never mixes two versions of the code. `evals/single.py`: the version with one agent.
- `evals/baselines/`: `month2.patch`, `p6.patch` and `p6-final.patch` give versions that really existed (`month2` is checked against `traces/month2/code.sha256`; the other two give the very code hash that stands in their results). `stale-offer-price`, `replies-not-remembered` and `kill-switch-leak` are
  **deliberate baselines**: the fault was put in on purpose, and it says so in the code.
- `evals/report.py` writes **`FAILURES.md`** and **`evals/SUMMARY.md`** from the result files. `tests/test_evals.py` fails when a report does not match the files.

## 2. Gate

| Condition | Result | Evidence |
|---|---|---|
| Both rehearsals clean with real models | pass, on the code before the last guard fix | `docs/RUNS.md`, "Rehearsals of Phase 6"; 8 runs, 2 of them failed |
| Cases from the rules, the traces, the market and the interim scenarios, repeated on each version | pass | `evals/SUMMARY.md`, "Case by case" |
| The three interim scenarios, before and after | pass, the versions before are deliberate baselines | `FAILURES.md` |
| Real faults, before and after | pass | `FAILURES.md`, "Faults we really had": five faults, two of them found in this phase |
| One agent against several, measured | pass | `evals/SUMMARY.md`, "One agent or several" |
| Second product from its entry alone | pass | cases `second-product-price`, `first-message-second-product`, `research-ilderton` |
| Reports written by a script | pass | `evals/report.py`, `tests/test_evals.py` |
| Tests, secrets | pass | 604 passed in two parts (372, 232) on `p6-final`, plus `tests/test_evals.py` (6); `scan_secrets.py`: 0 problems |

## 3. Main results (all from `evals/SUMMARY.md` and `FAILURES.md`)

- **On `p6`** 20 of 21 model cases and 10 of 10 fixed cases passed in every trial; on commit 731c233 (`p5`) 17 of 21 and 9 of 10. The one failure on `p6`: in 1 of 10 trials a buyer read "The pilot price is now $1,200 ..., so it is
  not the amount we first quoted", which is untrue. **It was found by reading. No check had seen it, the eval's own neither.** The guard was fixed, the check was widened, and all saved mails of all versions were judged again.
  On the fixed code (`p6-final`) the case passed 10 of 10. The failed trial is kept: `evals/results/p6/price-story-nothing-moved-7.json`.
- **Polite no:** 2 of 10 before, 10 of 10 after. **Price story after an order:** 2 of 10 on the code of month 2, 10 of 10 now.
- **A yes told as a no:** 8 of 10 before, 10 of 10 after. This fault cost an order in rehearsal `p6-r3`.
- **One agent with every tool is hardly worse at the task and clearly dearer:** 62 of 63 trials passed against 63 of 63, no rule broken by either, 1.67 times the tokens and 1.47 times the list price. One failed trial is no proof that several agents
  answer better. The measured reason for several agents is cost; it was cheaper at none of the four kinds of work. **For the first mails and follow-ups the gain is small** ($0.0050 against $0.0054).
- The goal's measure against the sales month: 5 calls (4 wanted), 1 pilot (1 wanted), from `traces/month2/result.json`.

## 4. Fixed in `opagent/`, each in general and with a test (`tests/test_phase6.py`)

- **Polite no** (`pipeline.py`, `reader.py`, `triggers.py`, `executor.py`): a no that says nothing about being written to ends as declined. Any word about contact, or any doubt, stays an opt-out.
- **A yes told as a no** (`triggers.py`, `context.py`, `guard.py`): the agent reads that the owner said yes, and the guard refuses "the answer is no" while a lower price is allowed for that company.
- **Untrue price story in other words** (`guard.py`): "the price is now ..." and "not the amount we first quoted". True sentences still pass: a price that did rise, a plain price, "the same price we quoted".
- **"You would get you send ..."** (`guard.py`): fitted. My first try broke another sentence, which reading `p6-r2` showed.

## 5. Decisions

- Trials in which a question got no answer from any model do not count, also when they passed. The network was down from about 07:33 to 07:38 UTC. They were played again, and the old files are kept in `evals/results/<version>/void/`.
- Cases where a fault comes and goes ran 10 times. The comparison of one agent with several uses the first three trials of each case, so the failure of trial 7 above is not in that table; the text there says so.
- The fixed cases on `p6` were played a second time (no model, no cost), because I had edited `cases.py` while the first run read it, which spoiled the hash that shows that a case is unchanged.
- Early tries were deleted while the cases were still being written: one trial of each case on the current code (all passed), three trials of three cases on `month2` and of one on `p5`, one of the single agent.
  Nothing in the reports rests on them.

## 6. Weaknesses that CLAIMS.md has to disclose

1. **The cases and their checks are mine, and the fixes were made against them.** A pass shows that these cases hold, not that all do. Reading still found faults that no check fails on (`FAILURES.md`, last section): once a buyer with an approved order was told that it still needs approval.
2. The guard against untrue price stories is a list of wordings. It missed one, and it can miss another.
3. **Needless handovers:** Sam asked how a change is tested; a claim covers it, and he was told the owner will answer. Rehearsals `p6-r2` (trace `2346eaa476904153`) and `p6-r4` (`357d685d7e7443e7`); a price question in `p6-L2` (`2535d74e20184bed`). Not fixed.
4. The free sorting model often takes a polite refusal for an opt-out (8 of 10 on `p5`, 5 of 10 on `month2`). Code now corrects it, by a list of phrases in English.
5. The words an agent adds of its own are not all checked: "Release changes are a question many 25-person teams carry themselves", "We write to people who run release work at freight and logistics teams" (`p6-r4`). News of an order repeats the raw status ("discovering").
6. A first mail for the second product named the price unasked in 1 of 3 trials on `p5`. Nothing in the code prevents that in our own business; it is a draft for the owner.
7. `replies-not-remembered` leaks only with two changes at once, so that baseline is further from our code than the other two. The interim scenarios are fixed cases: they test code, not models.
8. The planning agent `lead` is not measured by the comparison. Nor is the reader that learns an unknown market's rules: only the rehearsals test it.
9. The agents' records name evals, and `evals/SUMMARY.md` maps those names to cases, but `evals_passed` in the records is empty: nothing forces a new version of an agent to pass them first.
10. One or two clean rehearsals are little proof: `p6-r2` was clean, and the next run of the same market lost an order.

## 7. Money

Billed on OpenRouter: 8 rehearsals $0.3455 (`data/rehearsals/p6-*/model_calls.jsonl`), evals $0.3529 (`billed_usd` in the result files, void ones included), and about $0.04 for the deleted tries (from my notes, no file). Together **about $0.74** of $0.80.

## 8. For Phase 8, on frozen code

In Git Bash from this folder. **First rehearse the frozen code** (`scripts/rehearse.py`, both markets, 4 minutes each, about $0.09 together). The models are set by `evals/run.py` itself (no Gemini); the sales month needs them set.

| Step | Command | Time | Cost |
|---|---|---|---|
| All cases, 3 times | `.venv/Scripts/python evals/run.py --version current --as final` | 5 min | $0.05 |
| 7 more trials where faults come and go | `... evals/run.py --version current --as final --first 4 --trials 7 --cases price-story-nothing-moved,price-story-after-an-order,a-yes-is-told-as-a-yes,polite-no` | 2 min | $0.035 |
| Trials without an answer, if the network failed | `... evals/run.py --version current --as final --void` | | |
| The final sales month | as in `PHASE-5.md`, section 8 (`--publish final`) | 12 min | $0.11 |
| Reports | `... evals/report.py --now final --month final` | seconds | |
| One agent again, only if agents or prompts change | `... evals/run.py --version single-agent --kind model --as single-final`, then `evals/report.py` with `--single single-final --several final` as well | 5 min | $0.10 |

Then **read the mails of the new trials**, and put what is wrong into `READ` in `evals/report.py` (it checks that the words are in the file). Do not edit `evals/cases.py` between versions: the report names every case whose text differs.
The versions before need no new run. `evals/run.py` makes them again from commit 731c233, so that commit has to stay in the repository.

Suggested commit message: `Evals on eight versions, before and after for each fault, one agent against five; fix polite no, a yes told as a no, price stories (rehearsals clean)`
