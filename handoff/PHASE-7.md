# Phase 7: after graded run 1

Graded run 1 scored 62 (`docs/RUNS.md`, last part). Four general faults were fixed, each with a test in `tests/test_phase7.py`:

1. **A size limit covers the quote as well as the order.** `policy.py`: `_too_small`, `order_needs_yes`, `rule_problem`.
2. **A request to the owner names their rule and the company's size.** `policy.py` `why_yes`, used by `gate.py` `_ask`.
3. **When the owner's sentence about size also speaks of outreach, outreach waits too.** `reader.py` `check_limits`, limit `size_rule_covers_outreach`, `registry/schemas/rule.schema.json`.
4. **An inbound contact is recorded once per person.** `policy.py`, the key of `record_inbound_contact`.

Checks on this code: 618 tests passed, rehearsals p7-r1 and p7-L1 passed all their checks (one run each, so little proof), secret scan clean.

Not proven: that these fixes raise the graded score. Only another graded run shows that. The evals in `evals/results/p6*` ran on the code before these changes; Phase 8 runs them again.

Phase 8 starts from `handoff/PHASE-6.md`, section 8.
