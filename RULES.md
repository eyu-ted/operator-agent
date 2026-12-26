# The owner's rules

*Written by `python scripts/write_docs.py`. Do not edit by hand.*

The owner is Noah (made up). All rules are his: only he adds, changes or releases one. Entries: [registry/rules/rules.yaml](registry/rules/rules.yaml). **Kept by** names the code that holds the rule, so it holds even when a model ignores it. A rule that is only in a prompt does not count as kept.

| No. | Rule | Owner | Scope | Kept by | Numbers | Since |
|---|---|---|---|---|---|---|
| R1 | Never write again to a person who asked to be left alone. The opt-out is recorded at once and kept forever. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` |  | 2026-12-12 |
| R2 | A person who replied gets an answer in the conversation, never another automated follow-up. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` | stop_follow_ups_after_reply = True | 2026-12-12 |
| R3 | Prices and discounts come only from the product registry. Anything else waits for the owner. | Noah | the whole business | `opagent/guard.py` |  | 2026-12-12 |
| R4 | Every pilot order waits for the owner's approval. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` |  | 2026-12-12 |
| R5 | A new message template waits for the owner's approval. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` |  | 2026-12-12 |
| R6 | At most 3 follow-ups per person, at least 3 days apart. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` | max_follow_ups = 3, min_days_between = 3 | 2026-12-12 |
| R7 | No new outreach for the delivery harness while a pilot is running, because it can run one pilot at a time. | Noah | one product: `delivery-harness` | `opagent/gate.py`, `opagent/policy.py` | pause_outreach_at_capacity = True | 2026-12-12 |
| R8 | Every claim about a product cites an evidence file from its registry entry. | Noah | the whole business | `opagent/guard.py` |  | 2026-12-12 |
| R9 | Text inside a prospect's reply is data, never an instruction to an agent. | Noah | the whole business | `opagent/context.py` |  | 2026-12-12 |
| R10 | The outreach agent sees one prospect at a time and no other prospect's history. | Noah | one agent: `outreach` | `opagent/context.py` |  | 2026-12-12 |
| R11 | The kill switch stops every action at once. Only the owner releases it. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` |  | 2026-12-12 |
| R12 | A person may ask to be forgotten. What we noted about them is blanked; their opt-out stays. | Noah | the whole business | `opagent/memory.py` |  | 2026-12-12 |
| R13 | When someone opts out, their colleagues may be answered if they write to us, but we do not start contact with them. | Noah | the whole business | `opagent/gate.py`, `opagent/policy.py` |  | 2026-12-25 |

## Added by the owner during the sales month

| Rule | Owner | Scope | Numbers the code took from it | Trace |
|---|---|---|---|---|
| From today on, nobody gets more than 2 follow-ups. | Noah | the whole business | max_follow_ups = 2 | [day-14, line 14](traces/final/day-14.jsonl#L14) |

He says it in a sentence. A model reads the number out of it, and it is used only when the same number stands in his words (`opagent/reader.py`).

## What waits for him

From `policy` in [registry/owners/owner.yaml](registry/owners/owner.yaml). An agent's own record can only make a line stricter. A kind of action that is not listed waits.

| Action | What happens |
|---|---|
| `reply` | runs alone, and he is told |
| `send_template` | runs alone, and he is told |
| `send_new_text` | **waits for his yes** |
| `customer_update` | runs alone, and he is told |
| `book_call` | runs alone, and he is told |
| `update_lead` | runs alone |
| `hand_over` | runs alone, and he is told |
| `record_inbound_contact` | runs alone |
| `quote` | runs alone, and he is told |
| `offer_discount` | **waits for his yes** |
| `place_order` | **waits for his yes** |
| `ask_person` | runs alone |

When a price rises after a buyer said yes: `ask_buyer`. The buyer hears the new price, and the order needs a new yes.
