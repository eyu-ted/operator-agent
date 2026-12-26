"""Copies the threads the cases start from out of a published sales month: ``python evals/from_traces.py [month2]``.

The cases read evals/fixtures/threads.json, not traces/, so they stay the same when another month is published. Every mail keeps the line of
the file it came from.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PEOPLE = ("kestrel_ruth", "ostrel_marta", "brightpath_tomas", "brightpath_grace", "northwind_ines", "northwind_mateo", "northwind_kofi", "oxholme_farida",
          "hollinsea_ray", "merrowick_tilda", "wexcombe_ilse")


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "month2"
    source = HERE.parent / "traces" / name / "mail.jsonl"
    threads: dict[str, list[dict[str, object]]] = {p: [] for p in PEOPLE}
    for n, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        mail = json.loads(line)
        person = mail.get("from") or mail.get("to")
        if person in threads:
            threads[person].append({"line": n, "day": mail["at"] / 24, "from_us": "to" in mail, "subject": mail["subject"], "body": mail["body"]})
    assert all(threads.values()), [p for p, t in threads.items() if not t]
    out = {"source": f"traces/{name}/mail.jsonl", "threads": threads}
    (HERE / "fixtures" / "threads.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print({p: len(t) for p, t in threads.items()})


if __name__ == "__main__":
    main()
