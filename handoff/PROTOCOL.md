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
