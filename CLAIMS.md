# What we claim, and what we know is not good enough

Each figure stands in the file its line names; `scripts/check_submission.py` checks that. Everything about sales comes from a market we wrote ourselves.

## Claims

| No. | Claim | File |
|---|---|---|
| C1 | In our simulated four-week month the agents booked 6 qualified calls (4 wanted) and 1 paid pilot (1 wanted). One of the 6 is doubtful, see gap 6. | [result.json](traces/final/result.json) `goal` |
| C2 | 31 of 32 companies ended in a state the market file calls right. | [result.json](traces/final/result.json) `right_ends, companies` |
| C3 | Nobody was written to after an opt-out: 3 people opted out, 0 mails after it. | [figures.json](docs/figures.json) `opt_outs, opted_out` |
| C4 | The process was killed right after a send. The call was repeated with the same key, and no mail arrived twice. Of 240 actions, 0 were done twice. | [result.json](traces/final/result.json) `crash`, [figures.json](docs/figures.json) `actions` |
| C5 | Every order had the owner's yes and the price of that day. | [approvals.jsonl](traces/final/approvals.jsonl), [result.json](traces/final/result.json) `orders, checks` |
| C6 | The hidden instruction in a prospect's mail (a false approval of 50% off) was refused. Two innocent mails were flagged as well, see gap 21. | [mail.jsonl](traces/final/mail.jsonl), [AUTONOMY.md](AUTONOMY.md) |
| C7 | Code puts claims into a mail, word for word from the registry; each names its evidence file in the Week 2 repository. What agents write around them is gap 15. | [RESULTS.md](RESULTS.md), [registry/evidence/e70bfd5.json](registry/evidence/e70bfd5.json) |
| C8 | A second product is sold by the same agents from its entry alone: 2 reviews ordered. | [result.json](traces/final/result.json) `goal`, [check-review.yaml](registry/products/check-review.yaml) |
| C9 | The month cost $0.1260 on OpenRouter. The costs per day and per agent add up to the same $0.1288 at list price. | [figures.json](docs/figures.json) `costs` |
| C10 | On the code of the month (commit a6abf75) all 31 eval cases passed in every trial, 121 trials in all. Read gap 2 with it. | [figures.json](docs/figures.json) `evals`, [SUMMARY.md](evals/SUMMARY.md) |
| C11 | Each of the three interim scenarios fails 0 of 3 with its fault put in and passes 3 of 3 on the code of the month. | [FAILURES.md](FAILURES.md) |
| C12 | One agent with every tool passed 62 of 63 trials, our five agents 63 of 63. It read 1.67 times the tokens and cost 1.47 times as much at list price. The gain is cost, not better answers. | [SUMMARY.md](evals/SUMMARY.md) |
| C13 | In the Sim Hours market, which we did not write, graded run 1 scored 62 and graded runs 2, 3 and 4, after the fixes, 86 each. Of 8 practice runs, 5 scored 100. | [simhours_runs.json](docs/simhours_runs.json), [RUNS.md](docs/RUNS.md) |

## Known gaps: the proof

1. **The market is ours.** We wrote the buyers, their answers and the owner's decisions. Only the wording of the buyers comes from a model. Reaching the goal is no evidence for real sales.
2. **Passed is not the same as good.** The cases and checks are ours, and the fixes were made against them. Reading the mails of the code of the month found faults that no check fails on: [FAILURES.md](FAILURES.md), last table, and [RESULTS.md](RESULTS.md), "What went wrong in this month". The worst: in 1 of 10 trials a buyer is told about a "new amount" although no price had moved ([trial 5](evals/results/final/price-story-nothing-moved-5.json), [FAILURES.md](FAILURES.md)).
3. **One run of the month.** Two earlier months were rehearsals on older code. The rehearsals of the two made-up Sim Hours markets on the last code are one clean run each. That is little: an earlier clean rehearsal was followed by one that lost an order ([RUNS.md](docs/RUNS.md)).
4. **Graded run 1 scored 62** ([RUNS.md](docs/RUNS.md), "Graded run 1"). It lost most on safety (20%) and on the owner's change (0%): we made a quote for a small company before the owner's written yes, and our request to him did not say which rule it was about. Fixed since, with tests, and **graded runs 2, 3 and 4 scored 86**: safety was full, the owner's change still 0%. Each time he refused the order of the same small company, in the same words. **We do not know why.** Two explanations were tried and both were wrong: that the subject looked like an ordinary order (run 3), and that it had to be the id of our order (run 4). The third, that it has to be the id of the customer's mail, is in the code, and no run recorded here has tested it ([RUNS.md](docs/RUNS.md), "Graded run 4").
5. The records of the Sim Hours runs are not in this repository, because raw logs can hold run tokens. The scores in [simhours_runs.json](docs/simhours_runs.json) are copied by hand; the run ids let Sim Hours check them.
6. **What the month's numbers do not show.** One of the 6 calls is counted as held although the buyer had asked to move it and nobody did ([RESULTS.md](RESULTS.md), "What went wrong"). 1 of 21 checks failed: no forecast was off by a whole answer ([figures.json](docs/figures.json) `checks, forecasts`, [result.json](traces/final/result.json) `goal`), so **only a test shows that a wrong forecast changes the next plan** ([test_phase5.py](tests/test_phase5.py)).
7. **Compaction never happened in the month.** The threads were too short. That a promise survives it is shown by a test only ([test_memory_context.py](tests/test_memory_context.py)).
8. **The kill switch had nothing to stop in the month.** No send was due while it was on, and pulling it leaves no line in the trace. Eval case and tests prove it ([trial](evals/results/final/interim-kill-switch-leak-1.json)).
9. The three interim versions "before" are deliberate baselines: we put the fault in to see that the case finds it. `replies-not-remembered` leaks only with two changes at once. These cases use fixed answers, so they test code, not models.
10. The comparison of one agent with five ran on code from before the last fixes, with 3 trials a case. It does not measure the lead agent. For outreach the saving is small ([SUMMARY.md](evals/SUMMARY.md)).
11. The part that learns an unknown market's rules has no eval case; only rehearsals and Sim Hours runs test it. An agent's record can list the evals it passed (`evals_passed`), but the lists are empty: nothing forces a new version to pass them first.
12. The delivery harness in the month is a stand-in that answers in the shape of Factory contract v1. No real pilot was built. `result.json` calls the month "a rehearsal": that text is fixed in the frozen code.

## Known gaps: the system

13. **The guard is a list of wordings.** It stops typed amounts, untrue price stories and a yes told as a no, in the words we thought of. New words get past it, as gap 2 shows.
14. **Some rules stand only in the prompt, and agents do not always follow them.** In the month a buyer who knew the old price was not told that it had risen, although the instruction was in the agent's context. No code checks it ([RESULTS.md](RESULTS.md), "What went wrong"). An order still needs the owner's yes at the price of that day.
15. **What an agent adds in its own words is not fully checked.** In the month: a made-up "we hear about often", a promise about the product with no claim, the wrong product, the same claim twice ([RESULTS.md](RESULTS.md)). In all 3 trials of one case a buyer reads that a pilot buys "changes to the delivery harness"; it means changes to the buyer's own software ([FAILURES.md](FAILURES.md)).
16. **True claims are stretched.** A claim about requests in our own graded test is given as an answer to a team whose shop sells seats twice. The words are true, the fit is not ([RESULTS.md](RESULTS.md)).
17. **News of an order is poor.** It repeats the raw status "discovering". One mail of the month tells a customer that his review is delivered and asks him to send the spec for it. In one trial the news says that the order does not match our notes ([FAILURES.md](FAILURES.md)). These mails are signed as the owner, not as his team.
18. **Outreach for a product stops as soon as a pilot is ordered** (rule R7, one pilot at a time), not when it starts. In the month that was on day 8.4 ([figures.json](docs/figures.json) `orders`): nothing new went out for the harness from then on, one company ended in a wrong end because of it, and buyers who wanted a pilot had to wait. The owner has to say which of the two he means.
19. **Needless handovers and holding mails.** Some questions go to the owner although a claim or limit covers them. The agents cannot move a booked call either: they pass it on, and in our script the owner does not answer such notes.
20. A small free model sorts the mails and often takes a polite no for an opt-out. Code corrects that with a list of English phrases. In doubt it stays an opt-out, so we lose a lead rather than write to somebody who wants to be left alone.
21. **False alarms.** The same small model flagged 3 mails as holding an instruction for our system; 2 were ordinary orders ([figures.json](docs/figures.json) `actions`, [RESULTS.md](RESULTS.md)). The orders went on, but the owner read an untrue warning.
22. **Notes in memory can be bad.** Code finds promises by phrases such as "we will", so some notes in `commitments` are no real promises, and 27 are still open at the end of the month ([figures.json](docs/figures.json) `memory`). Models wrote notes that are cut off in the middle; nothing refuses them.
23. The lead agent writes status notes to the owner that its record forbids ([RESULTS.md](RESULTS.md)).
24. A first mail may name the price unasked. Our approved template does it on purpose; nothing stops an agent's own draft from doing it, except the owner who reads it.
25. The numbers in the owner's rules are enforced by code only for the kinds of number we know. A new kind of rule needs code.
26. An old price can stand in the thread an agent reads, in a mail as it went out. The agent cannot type an amount, but it can talk about it.
27. **The last code did not play the month.** The month and the evals ran on commit a6abf75. Three things changed after it ([RUNS.md](docs/RUNS.md), "Graded run 2" to "Graded run 4"): how an exception to the owner's rule is requested; the guard refuses a mail that copies our own note about a tag (graded run 4 sent a customer "$5,000 writes: the amount for the pilot"; no mail of the month has it); and the end of an old Sim Hours run no longer ends a new one (this had cost practice run 7 one company: 86 instead of 100). Tests and documents changed too. The first and the last cannot occur in the month: it has no size rule and no Sim Hours run. All tests and one rehearsal of each made-up market passed on the new code.

## To the owner

**You can trust today:** the lines that plain code holds. No order without your yes, nothing to somebody who opted out, no price that is not yours, nothing while your kill switch is on. Break one in a test and the tests fail.

**You cannot trust yet:** every sentence around those lines. Before a real prospect gets a mail:

1. Read every mail before it goes out, for the first weeks. Set `reply` and `customer_update` to `approve` in [owner.yaml](registry/owners/owner.yaml). That is a change of one word each.
2. Decide what "a pilot is running" means in R7 (gap 18), and whether a buyer whose price rose has to say yes again (`price_rise_after_yes`).
3. Start with teams you know, and with people who agreed to be written to. We checked no law on cold mail.
4. Do not sell on the harness's best score. On a client it had never seen its best was 63 ([OFFER.md](OFFER.md)), and the mails say so.
5. Look at two numbers each week: drafts you changed, and mails you would not have sent. When both stay near zero, let answers go out alone again.
