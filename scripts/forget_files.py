"""Take a person out of the raw logs, which ``Memory.forget`` does not reach (CLAIMS.md, gap 28).

    python scripts/forget_files.py --words wexcombe_ilse "Ilse" "Wexcombe Studio"          # only counts
    python scripts/forget_files.py --words wexcombe_ilse "Ilse" "Wexcombe Studio" --yes    # blanks the lines
    python scripts/forget_files.py --older-than 30 [--yes]                                 # deletes whole old log files

Every line of a *.jsonl file in the folder (default: data/) that holds one of the words becomes {"forgotten": true}; the number
of lines stays. Without --yes nothing changes. It works on lines that name the person: a log line with their words but none of
the words given here stays, so give the id, the name and the company. The databases are not touched: that is what
``Memory.forget`` is for. It refuses to run while the harness runs, because the harness is writing to these files.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opagent.lock import AlreadyRunning, SingleInstance  # noqa: E402

GONE = '{"forgotten": true}\n'


def logs(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.jsonl") if p.is_file())


def forget(folder: Path, words: list[str], really: bool) -> dict[str, int]:
    """File -> lines that name the person. Each file is written beside the old one and then put in its place."""
    names = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])" for w in words), re.I)
    found: dict[str, int] = {}
    for path in logs(folder):
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        hits = [bool(names.search(line)) for line in lines]
        if any(hits):
            found[path.relative_to(folder).as_posix()] = sum(hits)
            if really:
                new = path.with_name(path.name + ".new")
                new.write_text("".join(GONE if hit else line for hit, line in zip(hits, lines, strict=True)), encoding="utf-8", newline="")
                os.replace(new, path)
    return found


def expire(folder: Path, days: float, really: bool, now: float | None = None) -> list[str]:
    """Log files nobody wrote to for that many days."""
    limit = (now if now is not None else time.time()) - days * 86400
    old = [p for p in logs(folder) if p.stat().st_mtime < limit]
    for path in old if really else []:
        path.unlink()
    return [p.relative_to(folder).as_posix() for p in old]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--words", nargs="+", help="the person's id, name and company")
    what.add_argument("--older-than", type=float, metavar="DAYS")
    ap.add_argument("--folder", type=Path, default=ROOT / "data")
    ap.add_argument("--yes", action="store_true", help="really do it")
    args = ap.parse_args(argv)
    if args.words and any(len(w.strip()) < 3 for w in args.words):
        ap.error("each word needs three letters or more: a shorter one would blank lines about others")
    try:
        lock = SingleInstance(args.folder / "opagent.lock")
    except AlreadyRunning as exc:
        print(f"not now: {exc}")
        return 1
    try:
        if args.words:
            found = forget(args.folder, args.words, args.yes)
            left = forget(args.folder, args.words, False) if args.yes else found
            print(f"{sum(found.values())} lines in {len(found)} files name them; " + (f"blanked, {sum(left.values())} left" if args.yes else "nothing changed (add --yes)"))
            return int(args.yes and bool(left))
        old = expire(args.folder, args.older_than, args.yes)
        print(f"{len(old)} log files older than {args.older_than:g} days; " + ("deleted" if args.yes else "nothing changed (add --yes)"))
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
