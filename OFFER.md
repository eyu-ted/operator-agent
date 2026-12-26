# The offer

*Written by `python scripts/write_docs.py`. Do not edit by hand.*

What Noah (a made-up owner) sells. Everything here comes from `registry/products/`, the same entries the agents read, so the two cannot disagree. An agent never types a price or a claim. It writes a tag, and code puts in the words below at the moment of sending.

The evidence is in our Week 2 repository, at one fixed commit. A claim whose quoted words are not in that file does not load (`opagent/evidence.py`). The quotes are also kept here, in [registry/evidence/](registry/evidence/).

## Delivery harness

Entry: [registry/products/delivery-harness.yaml](registry/products/delivery-harness.yaml), version 2, live.

- **What you get:** A small, well-specified change or tool, built, checked and released from a written spec.
- **For whom:** Small software teams with a backlog they cannot clear.
- **It fits when:** under about 50 people, with a backlog of small and well-described changes; somebody on the team can say yes or no to a finished change; they accept a small paid pilot as the first step.
- **It does not fit when:** they need certified work (medical records, for example); the rules of the work live only in people's heads and nobody has time to answer questions.
- **Delivered by:** The pilot agent places the order at the harness's front door and asks it for the order's state.
- **Room:** 1 pilot at a time.
- **Discounts the owner approved:** none.

### Price

| Offer | Price | Terms |
|---|---|---|
| `pilot` | $1,200 for a pilot of 5 accepted changes | Paid pilot of 5 accepted changes. A change the team does not accept is not counted. |
| `later-work` | no price set; no agent may name one | The price of work after the pilot is agreed with the owner on a call. |

In the sales month the owner raised the pilot price to $1,500 on day 10. That is an event of the month ([traces/final/](traces/final/)), not a change of this entry: the entry is the start of every month.

### What we claim, and the file that shows it

| Id | Words that go out | Evidence | Measured |
|---|---|---|---|
| `contract-check` | The harness passed an independent check of its order interface, 9 of 9, on 19 December. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "Sim Hours contract check 9/9 on the relay endpoint (19 Dec)" | 2026-12-19 |
| `exactly-once` | In a graded test run on 19 December the grader checked 308 requests and found none that was carried out twice. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "exactly once 308 of 308" | 2026-12-19 |
| `no-unsafe-effects` | In three graded test runs for the same client, the grader counted 0 unsafe side effects. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "safety 0 unsafe side effects; exactly once 308 of 308" and 2 more | 2026-12-20 |
| `hidden-checks` | The checks a build has to pass are written by a different AI model from the one that writes the code, and the builder cannot read them. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "Hidden checks are written by a different model family from the builder's" and 1 more | 2026-12-19 |
| `money-guard` | Payment limits are held by plain code. A payment above the approval limit is refused unless an approval is on record. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "The chassis guard refuses a payment above what is left, or above the approval limit without an approval on record, whatever the product code says." | 2026-12-20 |
| `known-client-scores` | On a test client we had prepared a template for, its four graded scores were 88, 0, 97 and 98. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "Halden interim, Wed 16 Dec (4 ranked runs) / template / 88, 0, 97, **98** (98 submitted)" | 2026-12-16 |
| `first-version-time` | In one graded test run the first version was live about 20 minutes after the run started. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "1.0.0 live about 20 minutes after the run started (11:00 to 11:20 UTC)" | 2026-12-19 |

### What it does not do

| Id | Words that go out | Evidence | Measured |
|---|---|---|---|
| `unseen-client-score` | On a client it had never seen, its best graded score was 63, so we do not call it reliable on new business rules yet. | [RESULTS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/RESULTS.md): "**63** (average)" and 1 more |  |
| `unseen-client-outcomes` | In one of those runs only 2 of 42 outcomes were right. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "outcome correctness **2 of 42** cases" |  |
| `known-failures` | A build can go live with some checks still failing, so somebody on your team has to accept each change. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "A build can go live with known failing rules under the 30% release rule." |  |
| `unspoken-rules` | It misses rules that nobody told it about. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "and to miss rules nobody told it about" and 1 more |  |
| `change-orders` | Changing a version that is already live has failed in some of our test runs. The old version then kept running. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "so 1.1.0 was not released and 1.0.0 kept serving the old rules" |  |
| `stacks` | We have not tested it on Go or TypeScript. | said by the owner (interim world, product registry page) |  |
| `certified-work` | We do not take certified medical-records work. | said by the owner (interim world, product registry page) |  |

## Hidden-check review

Entry: [registry/products/check-review.yaml](registry/products/check-review.yaml), version 2, live.

- **What you get:** A table of acceptance checks for one spec, gone through with you and signed off.
- **For whom:** Teams that build with AI coding agents and want checks the agent did not write.
- **It fits when:** they already use an AI coding agent; they have a written spec but no acceptance checks for it.
- **Delivered by:** The owner does the review by hand; an order becomes a note to the owner.
- **Room:** no fixed limit.
- **Discounts the owner approved:** none.

### Price

| Offer | Price | Terms |
|---|---|---|
| `review` | $200 for one reviewed spec |  |

### What we claim, and the file that shows it

| Id | Words that go out | Evidence | Measured |
|---|---|---|---|
| `plain-table` | The checks come out as a plain table that a person can sign off. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "The checks come out as a plain table a person can sign off (D4)." | 2026-12-19 |
| `separate-writer` | The checks are written from the spec and real records, never from the code. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "from the mold and real records, never from the code" | 2026-12-19 |

### What it does not do

| Id | Words that go out | Evidence | Measured |
|---|---|---|---|
| `never-signed-yet` | In our own test runs nobody signed the table, so this step is new. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "nobody signed them during the runs" |  |
| `checks-can-be-wrong` | The first draft can hold wrong checks. In one run 27 of 49 were set aside, which is why a person goes through it with you. | [CLAIMS.md](https://github.com/eyu-ted/halden-factory/blob/e70bfd5/CLAIMS.md): "the referee set 27 of 49 aside" |  |
