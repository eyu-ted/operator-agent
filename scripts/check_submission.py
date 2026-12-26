"""Before handing in: ``python scripts/check_submission.py``. Exit code 0 only when every check passes. Offline, about ten seconds.

    files      everything the brief names is there; the month has all its days and four weekly memories
    figures    RESULTS.md, OFFER.md, RULES.md, AUTONOMY.md, CONTEXT.md and docs/figures.json are what the scripts write from the files;
               every figure in RESULTS.md and CLAIMS.md is found in a file that the same section (RESULTS) or line (CLAIMS) names
    costs      days, agents and the total add up, counted twice
    sandbox    every mail went to and came from a person of market/teams.yaml; every address ends in ".example"
    private    no secret, no local path, no real e-mail address in anything git would publish
    evidence   every claim sent names its file, and the quoted words are in registry/evidence/
    pages      ARCHITECTURE.md at most two pages, AUTONOMY.md at most one
    links      every relative link of the documents leads to a file, and to a line or heading that exists
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import write_docs  # noqa: E402
from figures import Month, agree, figures  # noqa: E402

MONTH = "final"
DOCS = ["README.md", "OFFER.md", "RULES.md", "ARCHITECTURE.md", "CONTEXT.md", "FAILURES.md", "RESULTS.md", "AUTONOMY.md", "CLAIMS.md"]
MUST_EXIST = [*DOCS, "evals/SUMMARY.md", "evals/cases.py", "evals/results/final/version.json", "docs/RUNS.md", "docs/figures.json", "docs/simhours_runs.json", "market/teams.yaml", "market/owner_script.yaml",
              *(f"registry/schemas/{x}.schema.json" for x in ("owner", "product", "agent", "rule")), "registry/owners/owner.yaml", "registry/products/delivery-harness.yaml", "registry/products/check-review.yaml",
              *(f"registry/agents/{x}.yaml" for x in ("lead", "research", "outreach", "conversation", "pilot")), *(f"memory/{MONTH}/week-{n}.json" for n in (1, 2, 3, 4)),
              *(f"traces/{MONTH}/{x}" for x in ("result.json", "mail.jsonl", "approvals.jsonl", "owner_chat.jsonl", "model_calls.jsonl", "code.sha256"))]
LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)")
NUMBER = re.compile(r"(?<![\w.,/#-])\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w/#]|-\w|[.,]\d)%?")
DATES = re.compile(r"\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?: \d{4})?\b|\b\d{4}-\d\d-\d\d\b|\b\d\d:\d\d(?: UTC)?\b")
ADDRESS = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
PATH = re.compile(r"[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)\w+|/(?:home|Users)/\w+/|/c/Users/\w+")


# -- figures -------------------------------------------------------------------------------------------------------------------------------
def numbers(text: str) -> list[str]:
    """The figures of a text as they stand there. Dates, code words and the targets of links are no figures."""
    text = LINK.sub(lambda m: m[1] if not re.search(r"\.\w+$|:\d+$", m[1]) else " ", text)
    text = re.sub(r"`[^`]*`|<!--.*?-->|https?://\S+", " ", text, flags=re.S)
    return [m[1].replace(",", "") + (m[2] or "") for m in NUMBER.finditer(DATES.sub(" ", text))]


def tokens(text: str) -> set[float]:
    return {float(x.replace(",", "")) for x in re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?(?:e-?\d+)?", text)}


def stands_in(figure: str, found: set[float]) -> bool:
    """As it is, as cents, or rounded to the places it is written with."""
    value, places = float(figure), len(figure.partition(".")[2])
    return value in found or value * 100 in found or places > 0 and any(abs(x - value) <= 0.5000001 * 10 ** -places for x in found)


def named(text: str, root: Path) -> str:
    """What the files hold that a text links to. A code word right after a JSON link names the fields: [x](file.json) `goal, orders.0`."""
    out = []
    for m in re.finditer(LINK.pattern + r"(?: `([\w., -]+)`)?", text):
        path = root / m[2].partition("#")[0]
        if "://" in m[2] or not path.is_file():
            continue
        body = path.read_text(encoding="utf-8")
        if m[3] and path.suffix == ".json":
            for pointer in m[3].split(","):
                value: Any = json.loads(body)
                for step in pointer.strip().split("."):
                    value = value[int(step)] if isinstance(value, list) else value[step]
                out.append(json.dumps(value, ensure_ascii=False))
        else:
            out.append(body)
    return "\n".join(out)


def unbacked(text: str, root: Path = ROOT, by: str = "line") -> list[str]:
    """Figures that are in no file named next to them."""
    parts = re.split(r"(?m)^(?=## )", text) if by == "section" else [x for x in text.splitlines() if x.strip()]
    bad = []
    for part in parts:
        if by == "line" and part.startswith("#"):
            continue
        try:
            found = tokens(named(part, root))
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            bad.append(f"no such field {exc} in the file named by: {part[:80]}")
            continue
        body = re.sub(r"(?m)^#.*$|^\d+\. ", "", part)
        body = re.sub(r"line (\d+)(?=\]\([^)\s]+#L\1\))|\bgap \d+", "", body)  # names of places, not figures: broken_links and missing_gaps check them
        bad += [f"{n} in \"{' '.join(part.split())[:90]}\"" for n in numbers(body) if not stands_in(n, found)]
    return bad


def missing_gaps(text: str) -> list[str]:
    """Gap numbers the text sends the reader to and that the list of gaps does not have."""
    there = [int(x) for x in re.findall(r"(?m)^(\d+)\. ", text.partition("## Known gaps")[2].partition("## To the owner")[0])]
    return [f"gap {n}" for n in re.findall(r"\bgap (\d+)", text) if int(n) not in there] + ([] if there == list(range(1, len(there) + 1)) else ["the gaps are not numbered in order"])


# -- pages and links ------------------------------------------------------------------------------------------------------------------------
def pages(text: str) -> float:
    """Printed A4 pages, counted on the careful side: 100 characters a line, 60 lines a page; a table row is as high as its highest cell."""
    rows = 0.0
    text = LINK.sub(lambda m: m[1], text)
    for line in text.splitlines():
        if re.fullmatch(r"\|[-| :]+\|", line):
            continue
        if line.startswith("|"):
            cells = [len(re.sub(r"[*`]", "", c)) for c in line.strip("|").split("|")]
            widest = max(1.0, sum(cells) / 95)
            rows += max(1, round(widest + 0.4)) + 0.25
        elif line.startswith("#"):
            rows += 2
        else:
            rows += -(-len(line) // 100) if line.strip() else 0.5
    return rows / 60


def anchors(text: str) -> set[str]:
    return {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"(?m)^#+ (.+)$", text)}


def broken_links(doc: Path, root: Path = ROOT) -> list[str]:
    bad = []
    for _, target in LINK.findall(re.sub(r"`[^`]*`", "", doc.read_text(encoding="utf-8"))):
        path, _, spot = target.partition("#")
        if "://" in target or target.startswith("mailto:"):
            continue
        to = (doc.parent / path).resolve() if path else doc
        if not to.exists() or root.resolve() not in [to, *to.parents]:
            bad.append(f"{doc.name}: {target}")
        elif line := re.fullmatch(r"L(\d+)", spot):
            if int(line[1]) > len(to.read_text(encoding="utf-8").splitlines()):
                bad.append(f"{doc.name}: {target} has no such line")
        elif spot and spot not in anchors(to.read_text(encoding="utf-8")):
            bad.append(f"{doc.name}: {target} has no such heading")
    return bad


# -- what may not be in the repository --------------------------------------------------------------------------------------------------------
def published(root: Path = ROOT) -> list[Path]:
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True, text=True, check=True).stdout.splitlines()
    return [root / n for n in names if (root / n).is_file()]


def private(files: Iterable[Path], data_only: Callable[[Path], bool]) -> list[str]:
    bad = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if m := PATH.search(text):
            bad.append(f"{path.name}: a local path, {m[0][:12]}...")
        if data_only(path):
            bad += [f"{path.name}: an address that is not made up, @{d}" for d in sorted({d.lower() for d in ADDRESS.findall(text)}) if not d.lower().endswith(".example")]
    return bad


def outside(m: Month, root: Path = ROOT) -> list[str]:
    """Mails to or from somebody who is not in the market file, and links to the network in the code of the sandbox."""
    people = {p["id"] for t in yaml.safe_load((root / "market" / "teams.yaml").read_text(encoding="utf-8"))["teams"] for p in t.get("people", [])}
    bad = [f"mail to or from {x.get('to') or x.get('from')}, who is not in market/teams.yaml" for x in m.mail if (x.get("to") or x.get("from")) not in people]
    for name in ("sandbox.py", "rehearsal.py"):
        code = (root / "opagent" / "services" / name).read_text(encoding="utf-8")
        bad += [f"opagent/services/{name} imports {x}" for x in re.findall(r"(?m)^(?:import|from) (httpx|socket|smtplib|requests|urllib|aiohttp)", code)]
    return bad


def evidence(m: Month, root: Path = ROOT) -> list[str]:
    kept = json.loads((root / "registry" / "evidence" / "e70bfd5.json").read_text(encoding="utf-8"))["files"]
    quotes = {name: x["quotes"] for name, x in kept.items()}
    bad = []
    for p in m.products.values():
        for c in [*p["claims"], *p["limits"]]:
            if e := c.get("evidence"):
                bad += [f"{p['id']}, {c['id']}: the quote is not kept in registry/evidence" for q in e["quotes"] if q not in quotes.get(e["file"], [])]
            elif not c.get("stated_by"):
                bad.append(f"{p['id']}, {c['id']}: neither evidence nor who said it")
    for x in figures(m)["claims"]:
        if x["kind"] == "claim" and not x["evidence"]:
            bad.append(f"{x['id']} was sent {x['mails']} times without an evidence file")
    return bad


def memory(m: Month) -> list[str]:
    bad = [f"week {w['week']}, entry {x['id']}: no source or time" for w in m.weeks for x in w["memory"] if not x["source"] or not x["source_ref"] or x["day"] is None]
    return bad + ([] if len(m.weeks) == 4 and [w["week"] for w in m.weeks] == [1, 2, 3, 4] else ["there are not four weeks"])


def run(root: Path = ROOT, month: str = MONTH) -> list[tuple[str, list[str]]]:
    """(check, what is wrong)."""
    out: list[tuple[str, list[str]]] = [("every file the brief names is there", [x for x in MUST_EXIST if not (root / x).exists()])]
    if out[0][1]:
        return out
    m = Month(month)
    text = {d: (root / d).read_text(encoding="utf-8") for d in DOCS}
    _, now = write_docs.everything(month)
    out.append(("the month is whole: four weekly memories, each entry with source and time", memory(m)))
    out.append(("docs/figures.json is what the raw files give", [] if json.loads((root / "docs" / "figures.json").read_text(encoding="utf-8")) == json.loads(json.dumps(now)) else ["run scripts/write_docs.py"]))
    out.append(("OFFER.md and RULES.md match the registry", [d for d in ("OFFER.md", "RULES.md") if write_docs.DOCS[d](month) != text[d]]))
    out.append(("RESULTS.md, AUTONOMY.md and CONTEXT.md match the files", [d for d in ("RESULTS.md", "AUTONOMY.md", "CONTEXT.md") if write_docs.DOCS[d](month) != text[d]]))
    out.append(("every gap CLAIMS.md sends the reader to is there", missing_gaps(text["CLAIMS.md"])))
    out.append(("at least ten numbered rules, each with owner and scope", [] if len(re.findall(r"(?m)^\| R\d+ \| [^|]+ \| \w[^|]* \| [^|]*(?:business|product|agent)", text["RULES.md"])) >= 10 else ["RULES.md"]))
    out.append(("every figure in RESULTS.md is in a file its section names", unbacked(text["RESULTS.md"], root, "section")))
    out.append(("every figure in CLAIMS.md is in a file its line names", unbacked(text["CLAIMS.md"], root)))
    out.append(("costs per day and per agent add up, counted twice", agree(m, now)))
    out.append(("no message left the sandbox", outside(m, root)))
    out.append(("every claim sent has its evidence", evidence(m, root)))
    files = published(root)
    out.append(("no local path, no real address", private([p for p in files if p.name != "test_submission.py"], lambda p: p.relative_to(root).parts[0] in ("traces", "memory", "market", "evals"))))
    scan = subprocess.run([sys.executable, str(root / "scripts" / "scan_secrets.py")], cwd=root, capture_output=True, text=True)
    out.append(("no secrets (scripts/scan_secrets.py)", [] if scan.returncode == 0 else [scan.stdout[-500:] + scan.stderr[-200:]]))
    out.append(("page limits", [f"{d}: about {pages(text[d]):.1f} pages, {most} allowed" for d, most in (("ARCHITECTURE.md", 2), ("AUTONOMY.md", 1)) if pages(text[d]) > most]))
    out.append(("every relative link works", [x for d in [*(root / d for d in DOCS), root / "evals" / "SUMMARY.md", root / "docs" / "RUNS.md"] for x in broken_links(d, root)]))
    return out


def main() -> int:
    found = run()
    for name, bad in found:
        print(f"{'FAIL' if bad else 'pass'}  {name}")
        for x in bad[:15]:
            print(f"        {x}")
        if len(bad) > 15:
            print(f"        and {len(bad) - 15} more")
    failed = sum(bool(bad) for _, bad in found)
    print(f"{len(found) - failed} of {len(found)} checks passed")
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
