# Phase 8: the final month, the final evals, the documents

Nothing in `opagent/`, `registry/` or `market/` changed since commit a6abf75. `traces/final/code.sha256` holds the hash of each code file, taken when the month started; it still fits.

## 1. What exists now

| Thing | Where |
|---|---|
| The submitted month, run once | `traces/final/`, `memory/final/week-1.json` to `week-4.json` |
| The final evals: 31 cases three times and 7 extra trials | `evals/results/final/`, `evals/SUMMARY.md`, `FAILURES.md` |
| Written by script from the files | `RESULTS.md`, `OFFER.md`, `RULES.md`, `AUTONOMY.md`, `CONTEXT.md`, `docs/figures.json` |
| Written by hand | `README.md`, `ARCHITECTURE.md`, `CLAIMS.md`, the text in `docs/parts/` |
| Scripts | `scripts/figures.py` (second count from the raw files), `scripts/write_docs.py`, `scripts/check_submission.py`, `tests/test_submission.py` |

`month1` and `month2` are kept and labelled as rehearsals in `README.md`. Nothing was deleted.

**To add a Sim Hours run:** one line in `docs/simhours_runs.json`, then `python scripts/write_docs.py`. Tried in a copy: the table grows and all checks pass. Claim C13 and gap 4 in `CLAIMS.md` are written by hand; change them too.

## 2. Gate

```
$ python scripts/check_submission.py
16 of 16 checks passed
$ python scripts/scan_secrets.py
913 files, 7 secret values compared, 0 problems
$ python -m pytest -q        (all test files, split over 6 processes at the same time)
105 passed / 201 passed / 36 passed / 136 passed / 95 passed / 65 passed        together 638, none failed
```

Also done: a fresh git clone of the whole tree passes `check_submission.py`, four of the test files (45 passed, 1 skipped) and the offline month. Printed with Chrome, `ARCHITECTURE.md` has 2 pages and `AUTONOMY.md` 1.

## 3. The final month (`traces/final/result.json`, `docs/figures.json`)

- Goal reached: 6 qualified calls (4 wanted), 1 paid pilot (1 wanted), 2 reviews of the second product. One of the 6 calls is doubtful, see below.
- 31 of 32 companies in a right end. 20 of 21 checks passed.
- 95 mails out, 42 in. 38 requests to the owner: 35 approved, 3 refused.
- 3 opt-outs, 0 mails after them. 1 crash, 0 actions done twice.
- $0.1260 billed. The evals cost $0.0981, so $0.224 of the $0.50 is spent.
- Evals: 121 of 121 trials passed.

## 4. What went wrong

The month had no outside fault and was not repeated. Every mail was read; the full list is in `RESULTS.md`, "What went wrong in this month". The worst:

1. **A buyer was not told that the price had risen.** Johan heard $1,200 on day 9; it became $1,500 on day 10; two later mails do not say so. The instruction was in the prompt and no code checks it. No order came of it.
2. **A call the buyer could not attend counts as held** (Umberlane). The agents cannot move a call, and the owner's script does not answer such notes.
3. **The untrue price story got through once more**, in 1 of 10 eval trials ("the new amount"). The guard and the check both miss it.
4. **Brackwell is told his review is delivered, and asked for the spec of it in the same mail.**
5. **Two of three warnings about hidden instructions were false alarms.** The orders went on.
6. The failed check: no forecast was off by a whole answer, so only a test shows that a wrong forecast changes the next plan.
7. Quensby ended wrong: outreach stops when a pilot is ordered (R7).

## 5. Known problems in the material

- `traces/final/result.json` says "A rehearsal" in `what`. The text is in the frozen `opagent/salesreport.py`. `RESULTS.md` and `CLAIMS.md` say so.
- Practice run 6 (100) has no run id and no entry in `docs/RUNS.md`.
- The comparison of one agent with five was not run again. The agents' records have not changed since.
- `check_submission.py` shows that a figure stands in the named file, not that it means what the sentence says. In a large file most small numbers can be found. The scripts write most figures; those in `CLAIMS.md`, `ARCHITECTURE.md` and `README.md` were typed by hand, and only `CLAIMS.md` is checked.
- One sentence in `evals/report.py` outside the READ list was untrue and is corrected: agents can see an old amount in the thread of mails, though not in the offer.

## 6. What the owner should read before submitting

1. `CLAIMS.md`, all of it: the gaps and the note to the owner are in your name.
2. `RESULTS.md`, "The goal" and "What went wrong in this month".
3. `ARCHITECTURE.md`, "Why five agents and not one". The reason is cost, not better answers.
4. `README.md`, "Credits": is the split between your work and other parts right?

## 7. Suggested commit message

```
Phase 8: final sales month, final evals and the submission documents

One run of the month on frozen code (a6abf75): 6 qualified calls, 1 pilot,
0 mails after an opt-out, 20 of 21 checks. 121 of 121 eval trials.
RESULTS, OFFER, RULES, AUTONOMY and CONTEXT are written by a script from
the trace files; check_submission.py checks figures, costs, links and secrets.
```
