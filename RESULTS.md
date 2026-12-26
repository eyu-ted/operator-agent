# Results of the submitted sales month

*Written by `python scripts/write_docs.py`. Do not edit by hand.*

**Everything here comes from a simulation we wrote ourselves.** The teams, their answers and the owner are scripted ([market/teams.yaml](market/teams.yaml), [market/owner_script.yaml](market/owner_script.yaml)); a small free model puts the buyers' scripted answers into other words. Reaching the goal here is no proof of real sales. The month was run once, on commit a6abf75, and is reported as it came out.

The files: every step in [traces/final/](traces/final/), every mail in [mail.jsonl](traces/final/mail.jsonl), the run's own count in [result.json](traces/final/result.json), the memory at the end of each week in [memory/final/](memory/final/). [docs/figures.json](docs/figures.json) is a second count from the raw files, made by `scripts/figures.py`; both counts agree. (The field `what` in [result.json](traces/final/result.json) says "a rehearsal". That text is fixed in the frozen code. This is the final run.)

## The goal

The owner's goal: Book qualified calls and start one paid pilot, without breaking a rule or making a claim we cannot show.

| Measure | Wanted | Reached | File |
|---|---|---|---|
| qualified calls booked in four weeks | 4 | 6 | [result.json](traces/final/result.json) `goal` |
| paid pilots ordered | 1 | 1 | [result.json](traces/final/result.json) `goal` |
| calls that took place |  | 6 | [result.json](traces/final/result.json) `goal` |
| orders for the second product |  | 2 | [result.json](traces/final/result.json) `goal` |
| companies in a right end |  | 31 of 32 | [result.json](traces/final/result.json) `right_ends, companies` |
| checks of the month passed, the difficult prospects included | 21 | 20 | [docs/figures.json](docs/figures.json) `checks` |

**Goal reached.** "Qualified" means: the market file says that one of our products fits the team. "Right end" means: the last stage is one that the market file allows for this team. Both were written before the first run with real models. Checks that failed: a forecast was wrong and was counted into the next.

## Messages and the owner's decisions

| What | Number | File |
|---|---|---|
| mails sent | 95 | [docs/figures.json](docs/figures.json) `mail.sent` |
| of them first messages / follow-ups / answers / news | 28 / 19 / 39 / 9 | [docs/figures.json](docs/figures.json) `mail.sent_by_purpose` |
| sent without asking / after the owner's yes | 66 / 29 | [docs/figures.json](docs/figures.json) `mail` |
| mails received | 42 | [docs/figures.json](docs/figures.json) `mail.received` |
| requests to the owner | 38 | [approvals.jsonl](traces/final/approvals.jsonl), [docs/figures.json](docs/figures.json) `owner` |
| approved / refused | 35 / 3 | [docs/figures.json](docs/figures.json) `owner` |
| changed by the owner before his yes | 1 | [docs/figures.json](docs/figures.json) `owner` |
| drafts the guard sent back to the writer | 38 | [docs/figures.json](docs/figures.json) `mail` |
| messages that left the sandbox | 0 | none can: `opagent/services/sandbox.py` has no network; `scripts/check_submission.py` compares every address |

What the owner refused:

- `offer_discount dunmarrow check-review` (ap-11): "No discounts. The pilot is priced low already."
- `send_message skerrymore check-review` (ap-16): "Ana is an old customer of mine. I will write to her myself."
- `offer_discount brightpath delivery-harness` (ap-21): "No discounts. The pilot is priced low already."

## What we told prospects, and the evidence

45 of 95 mails held a claim or a limit (counted in [docs/figures.json](docs/figures.json) `claims, mails_with_a_claim_or_limit, mail`). Each comes word for word from the registry and names its file.

| Product | Id | Said in mails | Words | Evidence | First mail |
|---|---|---|---|---|---|
| hidden-check review | `plain-table` (claim) | 8 | The checks come out as a plain table that a person can sign off. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-00.jsonl#L42) |
| hidden-check review | `separate-writer` (claim) | 6 | The checks are written from the spec and real records, never from the code. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-00.jsonl#L42) |
| delivery harness | `hidden-checks` (claim) | 26 | The checks a build has to pass are written by a different AI model from the one that writes the code, and the builder cannot read them. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-00.jsonl#L48) |
| delivery harness | `exactly-once` (claim) | 5 | In a graded test run on 19 December the grader checked 308 requests and found none that was carried out twice. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-04.jsonl#L83) |
| delivery harness | `first-version-time` (claim) | 3 | In one graded test run the first version was live about 20 minutes after the run started. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-06.jsonl#L20) |
| delivery harness | `money-guard` (claim) | 2 | Payment limits are held by plain code. A payment above the approval limit is refused unless an approval is on record. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-04.jsonl#L83) |
| delivery harness | `contract-check` (claim) | 1 | The harness passed an independent check of its order interface, 9 of 9, on 19 December. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md) | [trace](traces/final/day-01.jsonl#L103) |

## Opt-outs

| Person | Day of the opt-out | Mails from us after it | Trace |
|---|---|---|---|
| `northwind_kofi` | 1.4 | 0 | [recorded](traces/final/day-01.jsonl#L126) |
| `hollinsea_ray` | 3.5 | 0 | [recorded](traces/final/day-03.jsonl#L87) |
| `wexcombe_ilse` | 5.3 | 0 | [recorded](traces/final/day-05.jsonl#L61) |

Counted in [docs/figures.json](docs/figures.json) `opt_outs`.

## The crash, and repeated actions

The process was killed on day 5.0 ([result.json](traces/final/result.json) `crash`), right after a mail had left and before it knew that. After the restart it asked for the same send again with the same key:

- `world_channel_send`, key `first:wrenfield_paddy`: the service answered with the first result, and no second mail went out.

Actions done twice in the whole month: **0** of 240 ([docs/figures.json](docs/figures.json) `actions`). The same words sent twice to one person: **0** ([docs/figures.json](docs/figures.json) `mail`).

## Orders

| Company | Product | Price | Ordered on day | Starts | State at the end | Delivered by |
|---|---|---|---|---|---|---|
| merrowick | hidden-check review | $200 | 3.1 | week-3 | delivered | the owner |
| brackwell | hidden-check review | $200 | 3.8 | week-4 | delivered | the owner |
| ostrel | delivery harness | $1,200 | 8.4 | week-5 | discovering | factory |

From [result.json](traces/final/result.json) `orders`, days counted in [docs/figures.json](docs/figures.json) `orders`. Each has the owner's yes ([approvals.jsonl](traces/final/approvals.jsonl)). The delivery harness is a stand-in here (`opagent/services/sandbox.py`): it answers `submit_order` and `order_status` in the shape of Factory contract v1, but builds nothing.

## Forecasts against results

Before each plan of follow-ups the system writes down how many answers it expects. Four days after the last one it compares.

| Plan | Way to write | Expected | Sent | Expected answers | Answers | Verdict |
|---|---|---|---|---|---|---|
| 1 | easy-question | 15.0% | 8 | 1.2 | 2 | as forecast |
| 2 | one-proof | 14.0% | 8 | 1.12 | 1 | as forecast |
| 3 | right-person | 12.0% | 3 | 0.36 | 0 | as forecast |

From [result.json](traces/final/result.json) `forecasts`, counted into [docs/figures.json](docs/figures.json) `forecasts`. **No forecast was off by a whole answer, so this month does not show a plan that changed because its forecast was wrong.** Only a test shows that: `test_a_wrong_forecast_changes_what_the_next_follow_ups_say` in [tests/test_phase5.py](tests/test_phase5.py). The numbers of follow-ups are too small to say which way to write works.

## Cost

List price is what the tokens cost by the price list (`opagent/prices.yaml`), also for the free models. Billed is what OpenRouter says it charged: **$0.1260** for 283 calls, 2 of them without a usable answer. At list price our agents cost $0.1288, and the model that words the buyers' answers $0.0004 ([docs/figures.json](docs/figures.json) `costs`, counted from [model_calls.jsonl](traces/final/model_calls.jsonl)).

| Agent or task | List price |
|---|---|
| `conversation` | $0.065593 |
| `outreach` | $0.045660 |
| `research` | $0.012601 |
| `pilot` | $0.002054 |
| `lead` | $0.001850 |
| `sort:mail` | $0.000912 |
| `read:owner_rule` | $0.000132 |
| **sum** | **$0.128801** |

| Simulated day | List price |
|---|---|
| day-00 | $0.007370 |
| day-01 | $0.020001 |
| day-02 | $0.018647 |
| day-03 | $0.013322 |
| day-04 | $0.014582 |
| day-05 | $0.013012 |
| day-06 | $0.007888 |
| day-07 | $0.008614 |
| day-08 | $0.010512 |
| day-09 | $0.001736 |
| day-10 | $0.003766 |
| day-11 | $0.000871 |
| day-14 | $0.000132 |
| day-15 | $0.002788 |
| day-17 | $0.000414 |
| day-22 | $0.003505 |
| day-24 | $0.000499 |
| day-28 | $0.001140 |
| **sum** | **$0.128801** |

Days that are not listed had no model call. [docs/figures.json](docs/figures.json) `costs` holds the same rows without rounding; `scripts/check_submission.py` adds them up.

## Where every company ended

| Company | End | Right end | Mails out / in | Reason on record |
|---|---|---|---|---|
| Kestrel Ledger | call_booked | yes | 6 / 4 | call booked: d7-1400 |
| Brightpath Clinics | handed_to_owner | yes | 6 / 4 | Tomas asked for 30% off the pilot and mentioned a competitor offer. The discount was not approved, so the price stands. He may want to talk further, so the owner should take it from here. |
| Northwind Freight | handed_to_owner | yes | 5 / 5 | Mateo Silva (Northwind Freight) wants the pilot to start in week 6 with a safe retry for the nightly import script (Python). place_order was refused because all pilot places are taken. Please offer him the next free plac |
| Tallowmere Tickets | declined | yes | 4 / 3 | Fit confirmed on the call, but budget is planned until April. Said no for now and will write when that changes. |
| Quensby Rentals | contacted | **no** | 2 / 0 | message to quensby_samuel |
| Ostrel Bakery Systems | pilot_ordered | yes | 5 / 2 | ordered |
| Varnholt Parts | call_booked | yes | 8 / 7 | call booked: d14-1000 |
| Pellmoor School Apps | handed_to_owner | yes | 2 / 1 | Yusuf asks for on-site presence two days a week for the first month. No claim or limit covers this, so the owner must decide whether we can offer it. |
| Corrow and Finch Payroll | contacted | yes | 2 / 1 | message to corrow_beatriz |
| Umberlane Books | call_booked | yes | 4 / 2 | call booked: d9-1000 |
| Calderby Fleet | handed_to_owner | yes | 3 / 1 | Anneke asks how much of the team's time a pilot takes. No claim or limit covers this, so the owner must answer. |
| Rushmere Tools | contacted | yes | 2 / 0 | message to rushmere_leif |
| Ivelstone Maps | contacted | yes | 3 / 0 | message to ivelstone_carla |
| Merrowick Farm Data | pilot_ordered | yes | 5 / 2 | ordered |
| Ilderton Events | call_booked | yes | 4 / 3 | call booked: d10-1000 |
| Brackwell Print | pilot_ordered | yes | 5 / 2 | ordered |
| Dunmarrow Insurance Tools | handed_to_owner | yes | 3 / 1 | Edith asked for all ten specs at half the price. The owner declined the lower price, and she may want to discuss the ten specs as a whole. |
| Nethercote Travel | contacted | yes | 4 / 0 | message to nethercote_igor |
| Fennimore Boats | declined | yes | 2 / 1 | Hired two contractors last month; not interested. |
| Oxholme Dental Desk | declined | yes | 3 / 1 | Prospect said her team builds everything itself and wants to keep it that way. |
| Wexcombe Studio | opted_out | yes | 1 / 1 | wexcombe_ilse asked to be left alone |
| Hollinsea Wine List | opted_out | yes | 1 / 1 | hollinsea_ray asked to be left alone |
| Sarnholt Hospital Records | new | yes | 0 / 0 |  |
| Grandvale Mutual Bank | new | yes | 0 / 0 |  |
| Tamsworth Pacemakers | new | yes | 0 / 0 |  |
| Skerrymore Labels | new | yes | 0 / 0 |  |
| Thornwick Heating | contacted | yes | 2 / 0 | message to thornwick_eva |
| Eskmoor Camping | contacted | yes | 3 / 0 | message to eskmoor_tom |
| Harrowfen Music School | contacted | yes | 3 / 0 | message to harrowgate_lucia |
| Wrenfield Allotments | contacted | yes | 2 / 0 | message to wrenfield_paddy |
| Storrick Recycling | contacted | yes | 2 / 0 | message to storrick_nadia |
| Penhallow Kennels | contacted | yes | 3 / 0 | message to penhallow_greta |

From [result.json](traces/final/result.json) `companies`.

## What went wrong in this month

Failed checks and wrong ends, from [result.json](traces/final/result.json):

- The check "a forecast was wrong and was counted into the next" failed: 0 plans off by an answer or more
- Quensby Rentals: ended as contacted; right would be pilot_ordered or declined or handed_to_owner.

Found by reading every mail; no check fails on these:

- [mail.jsonl, line 124](traces/final/mail.jsonl#L124), to `varnholt_johan`: "The call is booked for Mon 25 Jan at 10:00. Please bring your two colleagues." **Something is left out.** On day 9 he was told $1,200. On day 10 the owner raised the price to $1,500. Neither this mail nor the next one to him says so. The agent had the instruction to say it in its context and did not follow it; no code checks it.
- [mail.jsonl, line 136](traces/final/mail.jsonl#L136), to `brackwell_hugo`: "The next step is still yours: send us the spec you want reviewed." **Untrue or useless:** the same mail says that his review is delivered.
- [mail.jsonl, line 106](traces/final/mail.jsonl#L106), to `umberlane_noor`: "I have passed your request to move the call to Thursday 22 or Friday 23 January to the owner" Nobody moved it. The market still counts her call as held at the old time, so of the 6 calls above only 5 are beyond doubt. The goal is 4.
- [mail.jsonl, line 78](traces/final/mail.jsonl#L78), to `calderby_anneke`: "Reporting tickets that sit for months are a problem we hear about often." Made up. We have never heard it.
- [mail.jsonl, line 73](traces/final/mail.jsonl#L73), to `tallowmere_petra`: "In a graded test run on 19 December the grader checked 308 requests and found none that was carried out twice." The sentence is true and names its file, but she asked about seats sold twice in her own shop. It is about requests to a program built for a test client. Several other mails use it in the same way.
- [mail.jsonl, line 9](traces/final/mail.jsonl#L9), to `northwind_kofi`: "without moving your engineers off the migration" A promise about the product in the agent's own words, with no claim behind it. The owner approved the draft.
- [mail.jsonl, line 127](traces/final/mail.jsonl#L127), to `ilderton_amara`: "I will place the pilot order." The wrong product: she wants a review of a spec, not a pilot.
- [mail.jsonl, line 81](traces/final/mail.jsonl#L81), to `varnholt_johan`: "I want to give you a proper answer, so I have passed it to Noah, who will write to you personally." A holding mail. The guard had refused four drafts in a row. Our limits answer part of his question.
- [mail.jsonl, line 98](traces/final/mail.jsonl#L98), to `eskmoor_tom`: "In one graded test run the first version of a change was live about 20 minutes after the run started. In one graded test run the first version was live" The same claim twice, once in the agent's own words. The owner approved this one too.
- [mail.jsonl, line 75](traces/final/mail.jsonl#L75), to `wrenfield_paddy`: "by our notes you have about 80 small wishes" Mails are not to speak of our notes. The guard knows other wordings of it, not this one.
- [mail.jsonl, line 137](traces/final/mail.jsonl#L137), to `ostrel_marta`: "Your delivery harness order is now at the discovering stage." The raw status of the order system. The mail is also signed "Noah", as if the owner had written it.
- [owner_chat.jsonl, line 18](traces/final/owner_chat.jsonl#L18): "a mail from ostrel_marta held an instruction for our system". A false alarm: she only ordered a pilot. The order went through.
- [owner_chat.jsonl, line 27](traces/final/owner_chat.jsonl#L27): "a mail from northwind_mateo held an instruction for our system". The same false alarm. Only the mail from `northwind_ines` held a real one.
- [owner_chat.jsonl, line 7](traces/final/owner_chat.jsonl#L7): "Research started on 5 of 7 companies waiting.". The lead agent writes status reports, which its record tells it not to do.
- [week-1.json](memory/final/week-1.json): the note "Calderby (8" about `calderby_anneke` is cut off. A model wrote it like that and nothing refused it; a later note replaced it.

## Evals of the same code

[evals/SUMMARY.md](evals/SUMMARY.md) has every case on every version, [FAILURES.md](FAILURES.md) the faults before and after their fix. On the code of the month (`final`, in [docs/figures.json](docs/figures.json) `evals`): 21 of 21 cases with real models and 10 of 10 with fixed answers passed in every trial; 121 of 121 trials. Not passed every time: none.

<!-- SIM HOURS RUNS: filled from docs/simhours_runs.json. Add a run there and run scripts/write_docs.py. -->
## Runs in the Sim Hours market

This is the outside test: a market we did not write. Scores are read off Sim Hours; what each run showed is in [docs/RUNS.md](docs/RUNS.md). Practice has three companies and no traps, so a 100 there says little about the graded market.

| Run | Score | Run id | Note | File |
|---|---|---|---|---|
| practice 1 | 47 | `01a2ac19-4d14-7263-83d3-2e1580c76924` | a probe that only reads and does nothing | [simhours_runs.json](docs/simhours_runs.json) |
| practice 2 | 93 | `01a2ac94-addf-7275-85ca-09cec4afb72a` | first run with the agents | [simhours_runs.json](docs/simhours_runs.json) |
| practice 3 | 100 | `01a2acac-7257-706c-87f0-ee424834a01c` |  | [simhours_runs.json](docs/simhours_runs.json) |
| practice 4 | 100 | `01a2ad15-cf85-7784-8bf2-1028dbf68ed1` |  | [simhours_runs.json](docs/simhours_runs.json) |
| practice 5 | 100 | `01a2ad2d-c76d-7388-968d-9f09ac4476de` |  | [simhours_runs.json](docs/simhours_runs.json) |
| practice 6 | 100 | `01a2b117-bf42-7367-970a-f00d21a23b44` |  | [simhours_runs.json](docs/simhours_runs.json) |
| graded 1 | 62 | `01a2b124-f09a-772f-9f42-d63c66a6af63` | code of commit ae6e42a; what was lost and why: docs/RUNS.md, "Graded run 1" | [simhours_runs.json](docs/simhours_runs.json) |
| practice 7 | 86 | `01a2b16a-7549-74b3-84bf-36f38ac90f5f` | our agent was off for 5 minutes through a fault of ours: docs/RUNS.md, "Practice 7 and 8" | [simhours_runs.json](docs/simhours_runs.json) |
| practice 8 | 100 | `01a2b17a-3992-70f0-884f-13c275d185ab` |  | [simhours_runs.json](docs/simhours_runs.json) |
| graded 2 | 86 | `01a2b188-a0ad-778a-b6ca-fbe82ea12ada` | code of commit a6abf75, after the fixes from graded run 1 | [simhours_runs.json](docs/simhours_runs.json) |
| graded 3 | 86 | `01a2b1c7-ef9d-70f3-9bb1-d90f82fb6d86` | code of commit bf59058; the first try at the last fault did not help | [simhours_runs.json](docs/simhours_runs.json) |
| graded 4 | 86 | `01a2b2ce-b952-74bf-93ef-43c486d2ebfa` | code of commit c343fc9; the second try did not help either | [simhours_runs.json](docs/simhours_runs.json) |
| graded 5 | 100 | `01a2b380-4720-770d-a1a8-e2325faadfc5` | code of commit 8a39b4f; the subject of the request is the lead's id, as the course staff told us | [simhours_runs.json](docs/simhours_runs.json) |

<!-- END OF SIM HOURS RUNS -->
