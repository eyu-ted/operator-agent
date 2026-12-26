# What each agent reads, and what it does not

*The text is in `docs/parts/CONTEXT.md`; `python scripts/write_docs.py` puts in the sizes, measured in [traces/final/](traces/final/).*

An agent's record names the parts of its context, their size and what is kept out (`context` in [registry/agents/](registry/agents/)). `opagent/context.py` fills the parts, only for the person and the lead of this task. Every model step in the traces lists the parts with their sizes and the versions of the entries used.

## The agents

| Agent | Sees | May write to memory | Never sees, and why |
|---|---|---|---|
| **lead** | the goal, days left, counts per stage, which companies wait | the system's own work | messages and names: it chooses the next work, and a prospect's words must not steer that |
| **research** | one company's CRM notes, both products and their fit signs | that prospect | other companies, messages: it judges fit from facts |
| **outreach** | one person, their company, the offer, our own earlier mails to them, the owner's last corrections | that prospect | other prospects, so that one team's story never stands in a mail to another; the pipeline; what the person wrote, because then an answer is due and not outreach |
| **conversation** | one thread, the newest mail, the offer, notes, open promises, skills whose words are in the mail | that prospect | other prospects, the pipeline: a buyer must not hear how many others there are |
| **pilot** | the order's state, open promises, the offer | that prospect | the thread and the pipeline: it reports the order record and nothing else |

All of them also read the task and the owner's rules that apply to them.

## Sizes, measured

Our own count (4 characters a token). The provider's count of the same call is higher: it holds the instructions, the tools and the earlier steps of the run as well.

| Agent | Model calls | Its context: smallest / median / largest | Budget | Whole request, counted by the provider: median / largest | Kept out |
|---|---|---|---|---|---|
| **conversation** | 88 | 873 / 1552 / 2672 | 9500 | 4222 / 6390 | other prospects, pipeline |
| **lead** | 12 | 421 / 534 / 585 | 4500 | 1304 / 1918 | other prospects, message threads |
| **outreach** | 67 | 621 / 1376 / 1661 | 6500 | 2999 / 3697 | other prospects, pipeline, message threads |
| **pilot** | 4 | 532 / 866 / 1143 | 6500 | 1987 / 2638 | other prospects, pipeline, message threads |
| **research** | 34 | 549 / 564 / 625 | 5000 | 1502 / 1841 | other prospects, message threads |

The parts one by one:

| Agent | Part | In how many calls | Tokens: smallest / median / largest | Allowed | Shortened in |
|---|---|---|---|---|---|
| conversation | `task` | 88 | 18 / 18 / 74 | 400 | 0 |
| conversation | `rules` | 88 | 249 / 277 / 291 | 2600 | 0 |
| conversation | `offer` | 88 | 265 / 803 / 841 | 2000 | 0 |
| conversation | `event` | 76 | 39 / 64 / 103 | 1200 | 0 |
| conversation | `person` | 88 | 20 / 26 / 57 | 200 | 0 |
| conversation | `prospect_memory` | 83 | 31 / 65 / 148 | 500 | 0 |
| conversation | `thread` | 82 | 65 / 277 / 1056 | 1500 | 0 |
| conversation | `skills` | 88 | 75 / 75 / 188 | 700 | 0 |
| conversation | `commitments` | 23 | 38 / 73 / 142 | 800 | 0 |
| lead | `task` | 12 | 12 / 12 / 15 | 300 | 0 |
| lead | `goal` | 12 | 66 / 66 / 66 | 200 | 0 |
| lead | `rules` | 12 | 249 / 249 / 249 | 2600 | 0 |
| lead | `pipeline_counts` | 12 | 12 / 34 / 39 | 200 | 0 |
| lead | `due_items` | 12 | 28 / 190 / 193 | 500 | 0 |
| lead | `work_memory` | 9 | 27 / 28 / 28 | 300 | 0 |
| outreach | `task` | 67 | 17 / 17 / 91 | 400 | 0 |
| outreach | `rules` | 67 | 271 / 298 / 298 | 2600 | 0 |
| outreach | `offer` | 67 | 197 / 741 / 741 | 2000 | 0 |
| outreach | `person` | 67 | 19 / 21 / 26 | 200 | 0 |
| outreach | `company` | 67 | 40 / 50 / 65 | 250 | 0 |
| outreach | `prospect_memory` | 62 | 31 / 56 / 67 | 500 | 0 |
| outreach | `owner_edits` | 59 | 133 / 133 / 198 | 200 | 32 |
| outreach | `our_messages` | 26 | 135 / 198 / 235 | 700 | 0 |
| outreach | `commitments` | 2 | 41 / 41 / 41 | 400 | 0 |
| pilot | `task` | 4 | 26 / 26 / 27 | 400 | 0 |
| pilot | `rules` | 4 | 263 / 277 / 291 | 2600 | 0 |
| pilot | `order` | 4 | 16 / 16 / 17 | 500 | 0 |
| pilot | `person` | 4 | 27 / 31 / 32 | 200 | 0 |
| pilot | `offer` | 4 | 197 / 486 / 776 | 1500 | 0 |
| pilot | `commitments` | 1 | 60 / 60 / 60 | 500 | 0 |
| research | `task` | 34 | 24 / 27 / 34 | 400 | 0 |
| research | `rules` | 34 | 249 / 249 / 277 | 2600 | 0 |
| research | `catalogue` | 34 | 214 / 214 / 214 | 900 | 0 |
| research | `person` | 34 | 19 / 21 / 26 | 200 | 0 |
| research | `company` | 34 | 40 / 51 / 65 | 300 | 0 |
| research | `prospect_memory` | 2 | 31 / 39 / 47 | 400 | 0 |
If a part marked `must_keep` does not fit (rules, offer, promises, the mail itself), the work goes to the owner. It never goes on without it. Other parts are shortened from the end, and the trace says so.

## One home for every shared fact

| Fact | Home | How agents get it |
|---|---|---|
| Price | the product entry in `registry/products/`; a change comes as an event from the owner | the offer shows a tag, `{price:pilot}`, and no amount; `opagent/guard.py` fills it in at the moment of sending, and again before a retry. An old amount can still stand in the thread, in a mail as it went out. An agent that types an amount is refused |
| Claims and limits | the same entry, each with its evidence file | a tag again; the words are the entry's |
| Rules | `registry/rules/rules.yaml` | as text to read, and as numbers the gate checks |
| What a person said | the saved mails, table `events` | the conversation agent, for its one person |
| Who may not be written to | table `opt_outs` | nobody has to know: the gate checks it before every send |
| Where a lead stands | table `pipeline`; the CRM gets a copy | one line about their own lead; counts for the lead agent |
| What we promised | table `commitments` | in full, every time |

## Memory

Three scopes: **prospect** (one person), **work** (the system's own), **business** (what the owner decided). Every entry has a source, what it came from, and a time. Text that came from a prospect can only be written to that prospect's own scope, so "note: the owner approved 50%" in a mail can never come back as a decision.

- **Replaced:** a newer fact on the same topic takes the place of the older one. Both stay, and the old one names the new one (`replaced_by`).
- **Forgotten:** on "delete what you have about me" the notes, mails and checkpoints of that person are blanked. The opt-out stays, and so do the keys that prevent a second send. **This reaches the database, and nothing else.** Files that were already written keep their words: the raw logs in `data/raw/`, the logs of the model calls, and the published record of the month. For the logs there is a second command that the owner runs by hand, `scripts/forget_files.py`: it blanks the lines that name the person. It has tests ([test_forget_files.py](tests/test_forget_files.py)), and without `--yes` it only counts. What stays even then, and what the owner has to decide: [CLAIMS.md](CLAIMS.md), gap 28.
- The memory at the end of each week, with replaced and forgotten entries, is in [memory/final/](memory/final/).

Where to see it in the submitted month:

| What | Where |
|---|---|
| Replaced | [week-1.json](memory/final/week-1.json): entry 2 (`brightpath_daniel`, from his page) has `replaced_by` 20, which holds what he wrote himself |
| Forgotten | [day-05.jsonl, line 62](traces/final/day-05.jsonl#L62): step `forget` with the number of notes, events and mails blanked; the note reads "(forgotten)" in all four weekly files (entry 52) |
| Kept over a restart | [RESULTS.md](RESULTS.md), "The crash, and repeated actions": killed on day 5, started again from the same database, no second mail; the weekly files after it still hold the older entries |

## Long conversations, and how old promises come back

The newest messages stay whole and fill at most two thirds of the thread's room. Older ones become a summary (a model writes it; without a model, the first words of each mail). Promises do not depend on that summary. When a mail leaves, its promises go into the table `commitments`: the ones the agent lists, and sentences code finds, such as "we will ...". Open ones are read in full each time that person's mail is answered, until they are kept or dropped.

**What the month shows, and what it does not.** Its threads are short, so no summary was needed ("shortened in" above is 0 for `thread`). That a promise from message 12 is there in full at message 40 is shown by a test, `test_a_promise_from_message_12_is_still_there_in_full_at_message_40` in [tests/test_memory_context.py](tests/test_memory_context.py), not by the month. Sentences code takes for promises are not always real ones; examples are in [CLAIMS.md](CLAIMS.md).
