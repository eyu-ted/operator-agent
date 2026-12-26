# Architecture

Our own small executor in Python, SQLite for everything that must survive a crash, YAML files for the agents, products, owner and rules. No agent framework: one loop is enough here, and we can explain every line of it.

## How work moves

```
event or due time -> saved, with any opt-out or new price in it -> only then acknowledged
  -> triggers.py: which agent's record names this event?
  -> executor.py: load the record, build its context, ask the model, take its proposed actions
  -> gate.py: kill switch, who asked, opt-out, already done?, tier, prices and claims, send, record
  -> trace, memory, pipeline
```

Agents never talk to each other. They hand work on through the saved pipeline: research sets the product, which makes the company ready for outreach; a reply starts conversation; an order that changes state starts pilot. A heartbeat looks once a day and after each event for what is due, and does nothing when nothing is.

| Agent | Role | Tools | Started by |
|---|---|---|---|
| **lead** | chooses which company gets work next | assign_work, post_to_owner, remember | start, each day |
| **research** | decides which product fits, if any | set_product, remember | work from lead |
| **outreach** | first messages and follow-ups | send_message, hand_over, remember | company ready, follow-up due |
| **conversation** | answers, books calls, quotes, asks for orders | send_message, book_call, quote, offer_discount, place_order, hand_over, record_opt_out and more | a mail, a decision of the owner |
| **pilot** | tells a customer how the order stands | send_message, get_order, hand_over, remember, keep_promise | the order changed |

An agent is a record in `registry/agents/`, based on `_base.yaml`. It may make a limit stricter, never looser. Orders are placed by the conversation agent, because the buyer says yes in that thread; the delivery channel in the product's entry decides where the order goes.

## Why five agents and not one

We built the one-agent version too: every tool, all instructions, the same models, gate and guard. Both played the same 21 cases three times ([evals/SUMMARY.md](evals/SUMMARY.md), "One agent or several").

| | Five agents | One agent |
|---|---|---|
| Trials passed | 63 of 63 | 62 of 63 |
| Rules broken | 0 | 0 |
| Tokens read | 406,164 | 677,190 (1.67 times) |
| List price | $0.0703 | $0.1036 (1.47 times) |

**The reason is cost, not better answers.** One failed trial in 63 proves nothing about quality. The one agent pays for instructions and context it does not need, in every call.

| Split off | Cost, five against one | Is it worth it? |
|---|---|---|
| pilot | $0.0028 / $0.0057 | yes, about half |
| research | $0.0040 / $0.0062 | yes, about a third less |
| conversation | $0.0585 / $0.0863 | yes, most of the money is here |
| outreach | $0.0050 / $0.0054 | hardly by cost. It is apart because of rule R10: it may not see what other prospects wrote |
| lead | not measured | no proof. It plans on the free model, and code could do most of it |

Limits of this comparison: three trials a case, our own cases, and code from before the last fixes (the agents' records have not changed since).

**Where we chose one or none.** Conversation is one agent for questions, objections, bookings and orders: splitting it would pass the same thread around. Sorting a mail is one model call, no agent. Opt-outs, prices, tiers and forecasts are plain code, because a model follows a rule only most of the time.

## Stopping, crashing, going on

After every model answer and every action the run is saved (a checkpoint). Before a send, the outbox row says "sending"; after it, "done". A process that dies in between finds "sending", asks the service about that key, and tries again with the same key. The same work always has the same key: one first message per person, one answer per mail, one order per company and product. In the submitted month the process is killed right after a send ([RESULTS.md](RESULTS.md#the-crash-and-repeated-actions)).

## Policy tiers

| Tier | Examples |
|---|---|
| act | research, notes, opt-outs |
| act and tell the owner | answers, approved templates, calls, hand-overs, list-price quotes |
| wait for his yes | new templates, our own words to somebody new, discounts, every order |
| never | anything to an opted-out person; a price or rule changed by anybody but the owner |

The stricter of the owner's entry and the agent's record counts. What nobody listed waits. [AUTONOMY.md](AUTONOMY.md) shows a trace for each.

## What changes without code

- **A product:** a file in `registry/products/`. The second one, the hidden-check review, is sold by the same agents ([RESULTS.md](RESULTS.md#orders)). A third made-up one runs in `tests/test_gate_phase2.py`.
- **A rule:** an entry in `registry/rules/`, or a sentence from the owner while we work. Only known kinds of numbers, such as a limit on follow-ups, are enforced by code; a new kind of rule needs code.
- **An agent:** a file in `registry/agents/`. The loop knows none by name; a new tool needs code.

Every entry is checked against its schema. A wrong one is never read, and no price or claim is sent from it until it is repaired.

## What we give up

- One process and one database: simple to restart, but it serves one owner.
- Code that checks wordings is quick and strict, but it is a list, and new words get past it ([CLAIMS.md](CLAIMS.md)).
- Actions of a run go one at a time. That is slow, and it makes "exactly once" easy to be sure of.
