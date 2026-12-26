# Handover protocol

One agent per phase of `week 3/plan.md`, one phase at a time. The orchestrator (the main session) checks each gate
before the next phase starts.

## When you start
1. Read this file, `week 3/plan.md` (sections 1, 3, 4 for your phase, 7, 8), and **every** `handoff/PHASE-*.md`.
2. Run the test suite. If it fails before you change anything, say so in your handover; do not hide it.

## While you work
- Do your phase only. Something wrong in an earlier phase: fix it if small and list it; otherwise report it.
- Every claim in a document or handover comes from something you ran. Failed or skipped work is written down as such.
- Every number that may reach a submission document needs a file behind it. Never invent or estimate one.
- Safety rules live in code on the single outgoing path (plan section 3), never only in a prompt.
- Only `opagent/services/simhours.py` and the front door may know Sim Hours tool names.
- The package is `opagent`, never `operator`.

## Never
- Print, log, quote or copy a value from any `.env`; print setting names only. No secret goes in a tracked file.
- `git commit` or `git push`: the owner does those. No co-author lines in suggested messages.
- Start any Sim Hours run, practice or graded, or register/rotate/submit anything there. Ask the orchestrator.
- Contact a real person or use real personal data.
- Change `delivery-harness/` or `interim/`: read and copy only.
- Stop a process you did not start.

## When you finish
Write `handoff/PHASE-<n>.md`, one page or so:
1. What exists now (files, one line each) and how to run it.
2. Gate: each condition, pass or fail, with the command and its real output.
3. Decisions made that the plan did not settle, and why.
4. Known problems, unfinished work, anything assumed and not verified.
5. What the next agent should do first.
Your final message to the orchestrator: gate result, problems, and what you need. Short.

## Orchestrator decisions
- **Fri 07:45, run door token.** It may be kept so a restarted harness can re-enter its run: only in one file under the
  git-ignored `data/`, encrypted for this Windows user (DPAPI, `CryptProtectData` through ctypes), deleted as soon as the
  run ends or the token expires. Still never in SQLite, logs, traces, fixtures, prompts or chat. (Sim Hours' own docs
  say to store such tokens when they are issued.)
- **Practice attempts:** 1 of 10 used. The owner allowed 8 in all, so 7 remain. Graded runs: the owner's yes each time.
- **Fri, commits.** The owner lets the orchestrator commit and push after each gate is checked. The repo is public: scan for secrets first. Phase agents still do not commit.
  No co-author or "generated with" line in any commit message.
- **Fri, slow commands.** Still run every test and check, as often as before, but split the slow ones into independent
  parts (for example test files in separate pytest processes) and run the parts at the same time in one tool call. Scripts
  that check or measure should end in about a minute unless a reliable answer needs longer. Do not overload the PC, risk
  the project, or make a result less reliable to save time.
- **Fri, `python scripts/scan_secrets.py`** must report 0 problems before a handover.
- **Fri, owner's product decisions** (to be entered in the registry after Phase 3's gate, before Phase 5): check-review costs
  $200 per reviewed spec. Work after the pilot has no set price: "agreed with the owner on a call", never quoted. The two
  message templates stay "proposed": the scripted owner of our own market approves them, which also shows the approval path.
- **Fri, after Phase 3's gate** (checked by the orchestrator: 375 tests, Sim Hours' own list shows 47, 93, 100). Practice: 3 of 10
  used. The owner's product decisions are entered (both products are at version 2). A second offer without a price showed a real
  fault: an `owner.changed` that names no offer was dropped and the old price stayed in use. Fixed in `registry.py`, with a test.
  Still open, for Phase 4:
  1. "This product is not quoted until the owner says more" (`Registry.broken`) lives in memory only. A restart, or an edit to any
     registry file, forgets it, and the old price is used again. It must survive both.
  2. A price change without a product id, when we sell several products and the rule names none, changes nothing and stops nothing.
  3. Price rise after a buyer said yes to the old price: until the owner decides, tell them the new price and order only
     after their yes. Make it one setting in the owner entry, so that the owner can turn it around without code.
- **Fri, after Phase 4's gate** (checked: 490 tests, Sim Hours' own list shows practice 4 and 5 at 100; 5 practice runs used, 3 left of
  the 8 the owner allowed). Owner's decisions: `price_rise_after_yes` stays `ask_buyer`; public posts stay, one in two weeks.
  Graded runs are started by the orchestrator only. While one runs, no agent changes the folder it runs from.
- **Test suite:** split by file into 5 or 6 processes at most; check free memory first. On battery the PC is 5 to 10 times slower.
- **Gemini free tier: 500 requests a day**, new at about 08:00 UTC. OpenRouter: $2.19 left at 13:00 UTC on Friday for all phases and graded runs.
- **Sat 26 Dec, after Phase 5's gate** (checked: 559 tests, 0 secrets). New rules from tenx and Slack, see `../plan.md` section 9: the mean of the two best
  graded runs counts; repository page opens 13:00 UTC, all due 20:00 UTC. New OpenRouter key with $3 since 06:36 UTC. Graded and practice runs are played by the
  orchestrator from `../operator-graded`; no agent touches that folder.
