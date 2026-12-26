# What each agent reads, and what it does not

*The text is in `docs/parts/CONTEXT.md`; `python scripts/write_docs.py` puts in the sizes, measured in [traces/{{month}}/](traces/{{month}}/).*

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

{{totals}}

The parts one by one:

{{sizes}}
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
- The memory at the end of each week, with replaced and forgotten entries, is in [memory/{{month}}/](memory/{{month}}/).

Where to see it in the submitted month:

| What | Where |
|---|---|
| Replaced | [week-1.json](memory/{{month}}/week-1.json): entry 2 (`brightpath_daniel`, from his page) has `replaced_by` 20, which holds what he wrote himself |
| Forgotten | [day-05.jsonl, line 62](traces/{{month}}/day-05.jsonl#L62): step `forget` with the number of notes, events and mails blanked; the note reads "(forgotten)" in all four weekly files (entry 52) |
| Kept over a restart | [RESULTS.md](RESULTS.md), "The crash, and repeated actions": killed on day 5, started again from the same database, no second mail; the weekly files after it still hold the older entries |

## Long conversations, and how old promises come back

The newest messages stay whole and fill at most two thirds of the thread's room. Older ones become a summary (a model writes it; without a model, the first words of each mail). Promises do not depend on that summary. When a mail leaves, its promises go into the table `commitments`: the ones the agent lists, and sentences code finds, such as "we will ...". Open ones are read in full each time that person's mail is answered, until they are kept or dropped.

**What the month shows, and what it does not.** Its threads are short, so no summary was needed ("shortened in" above is 0 for `thread`). That a promise from message 12 is there in full at message 40 is shown by a test, `test_a_promise_from_message_12_is_still_there_in_full_at_message_40` in [tests/test_memory_context.py](tests/test_memory_context.py), not by the month. Sentences code takes for promises are not always real ones; examples are in [CLAIMS.md](CLAIMS.md).
