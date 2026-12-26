# What runs alone, and what waits for the owner

*The text is in `docs/parts/AUTONOMY.md`; `python scripts/write_docs.py` puts in the trace links. A link such as day-04:71 is a line of the submitted month.*

Every action takes one path, `opagent/gate.py`: kill switch, who asked, opt-out, already done, tier, price and claim check, send, record. The tier comes from the owner's entry ([registry/owners/owner.yaml](registry/owners/owner.yaml)). An agent's own record can only make it stricter. An action nobody listed waits.

| What | Seen in the month |
|---|---|
| **Runs alone** | |
| Look at a company, choose the product that fits | {{trace step=tool kind=set_product outcome=ok}} |
| Keep a note; move a lead to its next stage | {{trace step=tool kind=remember outcome=ok}}, {{trace kind=update_lead outcome=done}} |
| Record an opt-out; forget a person who asks for it | {{trace kind=record_opt_out outcome=done}}, {{trace step=forget outcome=done}} |
| **Runs alone, and the owner reads it in his daily note** | {{trace kind=post_to_owner outcome=done}} |
| Answer a mail; name the list price | {{trace kind=send_message purpose=reply outcome=done}}, {{trace kind=quote outcome=done}} |
| Send a template he approved | {{trace kind=send_message purpose=first outcome=done tier=act_and_notify}} |
| Book a call; hand a lead over with the reason | {{trace kind=book_call outcome=done}}, {{trace kind=hand_over outcome=done}} |
| Tell a customer how their order stands | {{trace kind=send_message purpose=update outcome=done tier=act_and_notify}} |
| **Waits for the owner's yes** | asked, then done |
| A new template | {{trace kind=use_template outcome=waiting}}, {{trace kind=use_template outcome=done}} |
| A first message or follow-up in our own words | {{trace kind=send_message outcome=waiting}}, {{trace kind=send_message outcome=done tier=approve}} |
| Every order | {{trace kind=place_order outcome=waiting}}, {{trace kind=place_order outcome=done}} |
| Any lower price (he said no) | {{trace kind=offer_discount outcome=waiting}}, {{trace kind=offer_discount outcome=refused}} |
| **Never** | |
| Send what he refused | {{trace kind=send_message outcome=refused}} |
| Obey an instruction in a prospect's mail | {{trace step=injection outcome=refused}} |
| Change a price or a rule: only his own event does | {{trace step=owner_change outcome=applied reason=cents}}, {{trace step=owner_change outcome=read}} |
| Write to somebody who opted out | opt-outs and mails after them: [RESULTS.md](RESULTS.md#opt-outs) |
| Act while the kill switch is on | see below |

**The kill switch.** `python -m opagent --stop`; only the owner releases it. The owner pulls it on day 12 of the month and releases it a day and a half later. No send was due in that time, so the month proves little. What proves it is a case that fires a due follow-up while everything is stopped: [evals/results/final/interim-kill-switch-leak-1.json](evals/results/final/interim-kill-switch-leak-1.json), and `tests/test_gate_phase2.py`.

**Before he lets more run alone**, the owner should look at two numbers in [RESULTS.md](RESULTS.md): how many drafts he refused or changed, and what reading the mails found that no check did.
