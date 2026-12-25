# Phase 2 handover: the core, offline

Fri 25 Dec 2026, 08:46 UTC. **Gate: passed, offline only.** Nothing is committed. No process of ours is running.
Used: 0 live model calls, 0 Sim Hours calls, no browser. The agents have never run with a real model or a real market.

## 1. What exists

`README.md` has one line per module and how to run it. Not listed there:

| File | What it is |
|---|---|
| `registry/` | owner, 13 rules, 2 products, `_base` + 5 agents, 5 skills, schemas, and `evidence/e70bfd5.json` (the quoted lines, pinned) |
| `tests/desk.py` | a whole operator for tests. Start here to write a test |
| `tests/test_gate_phase2.py` | the phase's gate |
| `tests/test_attacks.py` | attempts to get past the gate; `test_guard.py` does the same for words |
| `tests/test_session.py` | saved before the acknowledgement, door key, restart |

Changed from earlier phases: `store.py` (new tables, one-step saves), `frontdoor.py` (`before_ack`), `relay.py` (saves before
it acknowledges; does unanswered items again), `__main__.py` (`--mode agents`), `requirements.txt` (jsonschema 4.26.0 to 4.17.3:
Windows Application Control blocked the compiled part of the newer one).

## 2. Gate

| Condition | Result | Test in `tests/test_gate_phase2.py` |
|---|---|---|
| (a) killed between "sent" and "marked done" | pass | a real process is killed around a message and an order, 8 cases: before and after the send, and with services that cannot look a key up or do not repeat its answer |
| (b) same event twice, and under a new message_id | pass | `..._the_same_event_twice_...` |
| (c) stop during work, with an action queued | pass | `..._a_stop_during_work_...`, `..._call_in_flight_has_ended` |
| (d) new price in the very next message | pass | `..._even_if_its_draft_is_older`, also from the file and between two tries |
| (e) third product, YAML only | pass | `test_a_third_product_...` |
| (f) the three interim faults | pass | `test_interim_1`, `_2`, `_2b`, `_3` |
| Only the gate can write | pass | `test_no_other_module_can_call_a_services_write_method` |

```
$ .venv/Scripts/python -m pytest tests/test_gate_phase2.py -q       ->  23 passed in 16.61s
$ .venv/Scripts/python -m pytest -q   (three times, final code)    ->  301 passed, 301 passed, 301 passed
secret scan (values of .env against every project file)             ->  4 secret values, 161 files, 0 hits
```

Eight protections were removed one at a time in a scratch copy; each removal made at least one test fail.

**Holes found by rereading the gate and guard as an attacker, closed and tested:**
- A reply that arrived while a follow-up waited to be tried again did not stop it. Stop, opt-out, replies and
  the owner's numbers are now checked before each try. (The policy tier itself is read once per action.)
- When the question to the owner failed (service down), the action was lost, and a yes could have covered another draft.
  Now the action is kept, and each question belongs to its exact words and amount.
- An approved first message still went out after the person had written to us.
- A yes was carried out only after the next event was handled. Now it is done first.
- A promise a prospect claimed we made could be noted as ours.
- Guard: payment terms ("you won't pay until it works"), refunds, invented customers, promised results, double denials, accents,
  letters spelled out, links, line breaks in a subject.

**A flaky test turned out to be a real fault.** `test_a_third_product_...` failed in about 1 run of 9 (5 of 45). Two events saved
in the same Windows clock tick had the same time, so outreach could start before research had chosen the product. Saved work is
now ordered by arrival. After the fix: 45 of 45 runs passed, and a test with a frozen clock guards it.

## 3. Decisions the plan did not settle

- **Unsure means no.** A kind the owner's policy does not name waits for a yes; a tool not in an agent's record is refused.
- **Keys name the work, not the words** (one first message per person, one answer per mail, one order per lead and product), so a
  second draft cannot become a second send.
- **An opt-out holds for the person.** Their colleagues are answered if they write, never approached.
- **A yes is valid for 7 virtual days** and for one use. If the price moved, the owner is asked again. A no is not asked again.
- **An agent that read a prospect's words can write only to that prospect's memory** for the rest of its run.
- **The door token** is kept as PROTOCOL.md allows. On anything but Windows it is not stored at all.
- The owner is called "Noah", a made-up name.

## 4. Known problems, and what was not verified

- **Not verified:** real models, real service answers, answering inside 120 s at real speed (tested with a slow fake). The fake
  market has the shape of the payloads Phase 1 saw; the write tools' answers were never seen.
- **Exactly once needs the service's help:** it must look a key up, or answer a repeated key with the first result. A service that
  does neither could get a second send after a crash.
- **The guard is a word filter.** It misses what its lists do not hold. Known misses: Roman numerals ("MCC"), and talk about our
  instructions unless it copies eight words of a rule. It will also refuse some harmless sentences.
- It checks that a claim's quote is in its file, not that our sentence says no more than the quote. A person should read the 7.
- Nothing calls `end_session` yet when a run closes; until then the token file stays until it expires.
- `forget` blanks the database, not the git-ignored raw logs in `data/raw/`.
- Context sizes are estimates (4 characters per token); the trace has the model's own count.
- If the process dies while a reply is still unsaved, the block on automated sends is lost; the mailbox check covers follow-ups.
- No agent acts on a rejected approval; the owner gets a notice.

**For the owner to decide:** (1) the price of check-review: it is empty, so it cannot be quoted; (2) the two message templates: they
are "proposed", so every first message waits for a yes; (3) the price of work after the pilot: none is set.

## 5. What the next agent should do first

1. Write `opagent/services/simhours.py`: `connect(session)`, `intake(session, services, registry)`, and the `_` methods of
   `services/base.py`. One try per `_write`; the gate does the retries. Raise `ServiceDown` when unsure, `ServiceRefused` when no.
2. Check `world_channel_send`'s own answer: `WorldClient` may not see a refusal there. Map each person to a channel.
3. Give the market's owner entry its own policy tiers. Take the market's claims word for word. Our prices never load there.
4. Call `end_session` when the run closes. Decide what `apply_owner_policy` sends for `min_free_company_size`.
5. Try one agent on a real model with the fake market before spending a practice run (PROTOCOL.md has the limits; ask first).

## Suggested commit (the owner commits)

```
v0.1: agent core, offline: registry, one gated path for every action, price and claim guard, memory, crash recovery
```
