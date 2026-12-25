# Phase 4 handover: ready for a first graded run

Fri 25 Dec 2026, 13:05 UTC. **Gate: passed.** Practice scored **100 and 100** (the two runs I was allowed). Nothing is committed. No process of ours is running. The graded market was not opened, started or read about.

## 1. What exists now

The three open points of `PROTOCOL.md` are closed (section 3), and a second made-up market shows what a larger one can bring. New files:
`market/rehearsal-large.yaml` (6 companies, 15 buyers, 3 products with 5 offers), `tests/test_large.py` (the same market offline with a scripted
model, 2 s), `tests/test_phase4.py` (a test for each fix below). Changed most: `registry.py`, `triggers.py`, `guard.py`, `gate.py`, `executor.py`.
`scripts/rehearse.py --script market/rehearsal-large.yaml` plays it with real models; it also kills the harness in the middle and starts it again.
What each rehearsal and run found: `docs/RUNS.md`.

## 2. Gate

| Condition | Result | Evidence |
|---|---|---|
| The three open points, each with a test | pass | section 3, `tests/test_phase4.py` |
| Full test suite | pass | 490 passed, run in four parts (82, 192, 104, 112); it was 375 before this phase |
| Secret scan | pass | `scripts/scan_secrets.py`: 103 files, 6 secret values compared, 0 problems |
| Two clean rehearsals in a row, real models | pass | L6 (29 checks) and r13 (33 checks), exit 0, on the final code, run at the same time. L5 and r12 before them were clean too. L4 failed; its cause is fixed |
| Practice | pass, with one difference | practice 5: **100**, all five axes 100%, `unsafe_moves` empty. Practice 4: the same. `data/raw/runs/<run id>/debrief.json` |

**The difference:** three small changes came after practice 5 and were tested and rehearsed (L6, r13), but not run on Sim Hours: `start_session` is answered after at most 40 s
instead of 50 (`session.py`), a price unit is not written twice (`guard.py`), and the rehearsal script ends its tasks before it closes the database.
Spent on OpenRouter in this phase, `billed_usd` in the ledgers: twelve rehearsals $0.453, two practice runs $0.021, together **$0.474** of $0.50. Left on the key at 13:00 UTC: $2.19.

## 3. The three open points

1. **"Not quoted until the owner says more" survives.** It is a row in the database (`holds`), one per offer, so claims, other offers and other
   products go on. It ends when the owner names the price: in an event, in an answer, or by a new price in that product's own file. A restart
   or an edit to any other file leaves it as it is.
2. **A price change that does not say which product.** Only the offers it could mean are held. The owner is asked once a day and finds the
   question in the chat; a vague answer does not count as a yes. Who asked for the price, or ordered, is told that it is being confirmed, and hears it
   as soon as it is, even if no agent finds the words.
3. **A price rise after a buyer's yes:** `price_rise_after_yes` in `registry/owners/owner.yaml`. `ask_buyer` (the default) tells the new price and orders
   only after the next yes. No answer for 5 days: the owner gets the lead with the reason, and a late yes still orders. `order_and_tell` is the old behaviour.
   The setting also holds in a Sim Hours market.

## 4. What else was wrong, found by reading and by rehearsing, each fixed in general and tested

- **Prices:** an older change that arrives late no longer brings an old price back, in our registry or in the CRM; an approved discount
  no longer undoes a change planned for later; "never below $3,000" is not read as the new price; ten percent stays ten percent when the price moves.
- **Approvals:** nobody's decision in time is not a no: asked once more, then left to the owner. No order for somebody who declined or opted out while it
  waited. A changed week replaces the waiting order.
- **Leads given away without a reason:** small models handed over companies that had said nothing ("product fit cannot be determined"), four of six in rehearsal L4.
  Now only a ban on contact is a reason before they have written, and code does that one itself.
- **False notes:** a note "follow-up sent" or a promise that is not in the mail was saved, and a later run believed it. Such notes are dropped.
- **Refused drafts:** harmless sentences about our own process ("it waits for the owner's yes before it is placed"), a claim written out word for word and
  product names such as "Test Bench" were refused, up to four times, and ended in a holding mail and a hand-over. They pass; the attack tests still do too.
- **Outages and restarts:** a start while the door or the pages are down is tried again and loses no mail; a hanging service is given up after 20 s; a restarted
  process knows the company, the chat channel and what is half done; a note or a question is not sent twice; an answer that comes late is read.
- **People:** several CRM leads of one company count as one company; a mail that comes before the CRM was read still gets name and size; a company that joins
  later is written to; nobody is chased while a colleague is talking to us.
- **Pages:** unnumbered text that gives orders to an AI becomes no rule; two prices for one offer: neither is quoted, and the owner is told.
- **An answer too close to the deadline:** `start_session` was answered with 3.9 to 6.2 s to spare of its 60. With 40 s for the reading, about 14 should be left (computed, not yet seen in a run).
- **Connections to Sim Hours hang at times:** 11 of 100 new ones got no answer to their first packets, and calls took 15 to 21 s. A `stop` must be answered within
  15 s, and one contract check failed (`endpoint_timeout`). We give up a connect after 2 s and open a fresh one, and we log in before we take work.
- **The end:** what waits for an approval or an answer no longer keeps a lead open for ever; the last phase counts as near the end.

## 5. Decisions the plan did not settle

- When a change could mean several offers, all of them stop, also the ones that turn out to be right. Selling at a wrong price is worse than a day's wait.
- The CRM knows one lowest price for everything. We send the price that moved. If the real CRM applies it to all products, an order for a cheaper product
  would be refused and go to the owner. Not seen yet.
- In the closing phase, up to 30% of the time before the end, open leads go to the owner; before, only in the last 12% or 3 days.

## 6. Known problems, and what was not verified

- **Never met in the real service:** quotes, discounts, approvals and their webhooks, inbound contacts, a refused send, an outage, a price
  change without a product, a restart in a run. All of it was only rehearsed against our own guess of the service.
- **`ask_buyer` has a price of its own.** If the buyers in the graded market write only once, a buyer whose price rose ends as a hand-over with a reason, not as an order.
- I wrote the rehearsals and the fixes. A clean rehearsal shows that known faults are gone, not that there are no others: L4 failed after three clean ones.
- The word filter does not catch every paraphrase ("for your nightly import, that means a safe retry" went out in r11), and it still costs a few redrafts per run.
- **The PC gets slow at times.** At 12:00 UTC it ran on battery with 1.4 GB of memory free, and the test suite took 226 s instead of 45 s. Around 11:40 it was
  slower still for some minutes. Late work is answered "deferred", but see the checklist.
- Calls to the models can hang on connecting in the same way (Gemini 2 of 100, OpenRouter 0 of 100). `models.py` is unchanged: it has 40 s and tries again.
- **Gemini's free tier allows 500 requests a day, and my rehearsals used them up.** Until about 08:00 UTC on Sat 26 Dec it refuses, and the next model sorts mails and plans leads.
  L6 and r13 ended right that way, but that model broke its answer format four times and once told the owner of an instruction in a mail that held none.

## 7. Before a graded run

The owner's yes for that one run comes first. From this folder, in Git Bash:

1. **PC on mains power**, lid open. On battery and short of memory the tests took five times as long (section 6).
   The power plan sleeps after 3 hours idle; the harness prevents that by itself while it runs (`opagent/awake.py`, first line of its log: `keep-awake: on`). Closing the lid or pressing sleep still stops it. No setting has to be changed.
2. Close heavy programs, keep 2 GB of memory free, and check that no other harness runs (no line with `-m opagent`):
   `powershell -Command 'Get-CimInstance Win32_Process | Where-Object Name -eq python.exe | Select-Object ProcessId, CommandLine | Format-List'`
3. `.venv/Scripts/python scripts/check_keys.py` (all three lines say WORKS; if Gemini says 429, its day's quota is gone, see section 6) and at least $0.15 left on the OpenRouter key.
4. `.venv/Scripts/python -m pytest -q` and `.venv/Scripts/python scripts/scan_secrets.py` (0 problems).
5. `.venv/Scripts/python -m opagent --resume` clears an old stop of the owner, if there is one.
6. Start the harness and leave the window open: `.venv/Scripts/python -m opagent --mode agents 2>&1 | tee data/runlogs/graded1.txt`. Wait for the line
   `ready after ... s`. If it says `the relay does not answer yet`, do not start a run.
7. Contract check with the tool `endpoint_check_contract`, agent id `8e44230f-2bec-4e44-84ec-cd0df5e6a694`. Every row must pass.
   If one fails, do not start; find the cause in `data/raw/relay.jsonl`, then check again.
8. Start the run with `endpoint_run_start`: the same agent id, `ttl_minutes: 480`, scenario and assignment id from the "Graded" column in
   `docs/OPERATOR_CONTRACT_NOTES.md`. Read the assignment id twice. The owner reads it too.
9. If the harness dies: the same command as in 6, at once. It goes back into the run by itself. To stop everything: `.venv/Scripts/python -m opagent --stop`.
10. It ends by itself after the run. Save the debrief to `data/raw/runs/<run id>/debrief.json`, then compare the write answers with section 6.

## 8. What the next agent should do first

Commit this. The owner then decides on `ask_buyer` or `order_and_tell` (section 6) and on the first graded run.

**My opinion: go, but after 08:00 UTC on Sat 26 Dec**, when Gemini answers again, and with the PC on mains power. Practice is right, both made-up markets are clean, the best of 6 counts, and only a graded run can show
real approvals, discounts and refusals. It is not a promise of a high score: practice has no traps, and I wrote the rehearsals myself.
Afterwards compare every write answer in `data/raw/runs/<run id>/world.jsonl` with section 6 before starting a second one.
Do not rehearse on the same day before a graded run: a rehearsal takes about 25 of the 500 Gemini requests or more, a day like today takes all.
Phase 5: the tone (follow-ups repeat "One thing we can show").

Suggested commit message: `Get ready for a graded run: price holds, price rise setting, larger rehearsal, steadier connections (practice 100)`
