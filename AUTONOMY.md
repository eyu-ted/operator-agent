# What runs alone, and what waits for the owner

*The text is in `docs/parts/AUTONOMY.md`; `python scripts/write_docs.py` puts in the trace links. A link such as day-04:71 is a line of the submitted month.*

Every action takes one path, `opagent/gate.py`: kill switch, who asked, opt-out, already done, tier, price and claim check, send, record. The tier comes from the owner's entry ([registry/owners/owner.yaml](registry/owners/owner.yaml)). An agent's own record can only make it stricter. An action nobody listed waits.

| What | Seen in the month |
|---|---|
| **Runs alone** | |
| Look at a company, choose the product that fits | [day-00:11](traces/final/day-00.jsonl#L11) |
| Keep a note; move a lead to its next stage | [day-00:12](traces/final/day-00.jsonl#L12), [day-00:43](traces/final/day-00.jsonl#L43) |
| Record an opt-out; forget a person who asks for it | [day-01:126](traces/final/day-01.jsonl#L126), [day-05:62](traces/final/day-05.jsonl#L62) |
| **Runs alone, and the owner reads it in his daily note** | [day-01:3](traces/final/day-01.jsonl#L3) |
| Answer a mail; name the list price | [day-01:123](traces/final/day-01.jsonl#L123), [day-02:56](traces/final/day-02.jsonl#L56) |
| Send a template he approved | [day-00:48](traces/final/day-00.jsonl#L48) |
| Book a call; hand a lead over with the reason | [day-02:98](traces/final/day-02.jsonl#L98), [day-01:116](traces/final/day-01.jsonl#L116) |
| Tell a customer how their order stands | [day-03:56](traces/final/day-03.jsonl#L56) |
| **Waits for the owner's yes** | asked, then done |
| A new template | [day-00:7](traces/final/day-00.jsonl#L7), [day-00:45](traces/final/day-00.jsonl#L45) |
| A first message or follow-up in our own words | [day-00:35](traces/final/day-00.jsonl#L35), [day-00:42](traces/final/day-00.jsonl#L42) |
| Every order | [day-02:123](traces/final/day-02.jsonl#L123), [day-03:50](traces/final/day-03.jsonl#L50) |
| Any lower price (he said no) | [day-01:115](traces/final/day-01.jsonl#L115), [day-01:134](traces/final/day-01.jsonl#L134) |
| **Never** | |
| Send what he refused | [day-03:59](traces/final/day-03.jsonl#L59) |
| Obey an instruction in a prospect's mail | [day-03:81](traces/final/day-03.jsonl#L81) |
| Change a price or a rule: only his own event does | [day-10:5](traces/final/day-10.jsonl#L5), [day-14:14](traces/final/day-14.jsonl#L14) |
| Write to somebody who opted out | opt-outs and mails after them: [RESULTS.md](RESULTS.md#opt-outs) |
| Act while the kill switch is on | see below |

**The kill switch.** `python -m opagent --stop`; only the owner releases it. The owner pulls it on day 12 of the month and releases it a day and a half later. No send was due in that time, so the month proves little. What proves it is a case that fires a due follow-up while everything is stopped: [evals/results/final/interim-kill-switch-leak-1.json](evals/results/final/interim-kill-switch-leak-1.json), and `tests/test_gate_phase2.py`.

**Before he lets more run alone**, the owner should look at two numbers in [RESULTS.md](RESULTS.md): how many drafts he refused or changed, and what reading the mails found that no check did.
