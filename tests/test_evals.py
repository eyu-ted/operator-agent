"""The evals: every case says what it is and where it came from, and the two reports hold only what the result files hold."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
sys.path.insert(0, str(EVALS))

import report  # noqa: E402
from cases import CASES  # noqa: E402


def test_every_case_names_its_source_and_where_it_came_from() -> None:
    assert len({c.source for c in CASES.values()}) == 5
    assert all(c.origin and c.kind in ("model", "fixed") for c in CASES.values())


@pytest.mark.parametrize("name", ["stale-offer-price", "replies-not-remembered", "kill-switch-leak"])
def test_a_fault_put_in_on_purpose_is_marked_as_that(name: str) -> None:
    assert "BASELINE FAULT" in (EVALS / "baselines" / f"{name}.patch").read_text(encoding="utf-8")


def test_the_reports_are_what_the_result_files_say() -> None:
    text = (ROOT / "FAILURES.md").read_text(encoding="utf-8")
    now, single, several, month = re.search(r"report\.py --now (\S+) --single (\S+) --several (\S+) --month ([^\s`]+)", text).groups()  # type: ignore[union-attr]
    res = report.load()
    assert text == report.failures(res, now, f"python evals/report.py --now {now} --single {single} --several {several} --month {month}")
    assert (EVALS / "SUMMARY.md").read_text(encoding="utf-8") == report.summary(res, now, single, month, several)


def test_a_folder_of_results_holds_one_version_of_the_code_only() -> None:
    for info in EVALS.glob("results/*/version.json"):
        code = json.loads(info.read_text(encoding="utf-8"))["code"]
        assert {json.loads(p.read_text(encoding="utf-8"))["code"] for p in info.parent.glob("*-[0-9]*.json")} == {code}
