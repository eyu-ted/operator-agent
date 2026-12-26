"""The checks before handing in find what they are for, and the repository passes them."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_submission as check  # noqa: E402
import write_docs  # noqa: E402


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "r.json").write_text(json.dumps({"goal": {"calls": 5, "pilots": 1}, "cost": 0.10434, "price_cents": 120000, "sent": 1081}), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("line", ["5 calls ([r](r.json) `goal`)", "It cost $0.104 ([r](r.json))", "The pilot costs $1,200 ([r](r.json))", "1,081 mails ([r](r.json) `sent`)", "On 26 Dec 2026 nothing happened"])
def test_a_figure_that_stands_in_its_file_passes(root: Path, line: str) -> None:
    assert check.unbacked(line, root) == []


@pytest.mark.parametrize("line", ["6 calls ([r](r.json) `goal`)", "It cost $0.105 ([r](r.json))", "5 calls", "1,081 mails ([r](r.json) `goal`)", "5 calls ([r](r.json) `goals`)", "81 mails ([r](r.json) `sent`)"])
def test_a_figure_without_its_file_is_found(root: Path, line: str) -> None:
    assert check.unbacked(line, root)


def test_a_figure_counts_only_in_the_section_that_names_its_file(root: Path) -> None:
    assert not check.unbacked("## A\n5 calls\n\n[r](r.json)\n## B\nnone\n", root, "section")
    assert check.unbacked("## A\n5 calls\n## B\n[r](r.json)\n", root, "section")


def test_a_line_number_or_a_gap_number_is_no_figure_but_must_lead_somewhere(root: Path) -> None:
    assert check.unbacked("[r, line 7](r.json#L7), see gap 9", root) == []
    assert check.unbacked("[r, line 7](r.json#L8)", root)
    assert check.missing_gaps("see gap 2\n## Known gaps\n1. a\n2. b\n## To the owner\n1. c") == []
    assert check.missing_gaps("see gap 3\n## Known gaps\n1. a\n2. b\n## To the owner\n1. c") == ["gap 3"]


def test_broken_links_are_found(root: Path) -> None:
    doc = root / "d.md"
    doc.write_text("# One heading\n[a](r.json) [b](#one-heading) [c](https://example.org/x) [d](r.json#L1)", encoding="utf-8")
    assert check.broken_links(doc, root) == []
    doc.write_text("# One heading\n[a](gone.json) [b](#two) [d](r.json#L9) [e](../../outside.md)", encoding="utf-8")
    assert len(check.broken_links(doc, root)) == 4


def test_private_things_are_found(root: Path) -> None:
    for name, text in {"a.txt": "see C:\\Users\\Somebody\\x", "b.txt": "write to ana@realmail.com", "c.txt": "ana@skerrymore.example and /home/me/x"}.items():
        (root / name).write_text(text, encoding="utf-8")
    assert [b.split(":")[0] for b in check.private(sorted(root.glob("*.txt")), lambda p: True)] == ["a.txt", "b.txt", "c.txt"]


def test_a_long_document_is_found() -> None:
    assert check.pages("word " * 200 + "\n") < 1 < check.pages(("word " * 100 + "\n\n") * 40)


def test_a_mail_to_somebody_who_is_not_in_the_market_is_found() -> None:
    m = check.Month(check.MONTH)
    assert check.outside(m) == []
    m.mail.append({"to": "a_real_person", "body": "hello", "at": 1.0})
    assert len(check.outside(m)) == 1


def test_costs_that_do_not_add_up_are_found() -> None:
    m = check.Month(check.MONTH)
    f = check.figures(m)
    assert check.agree(m, f) == []
    m.calls.append({**m.calls[0], "cost_usd": 0.01, "billed_usd": 0.01})
    assert check.agree(m, check.figures(m))


def test_words_nobody_wrote_cannot_be_reported() -> None:
    with pytest.raises(SystemExit):
        write_docs._line_of(check.Month(check.MONTH), "ostrel_marta", "words that are in no mail")


def test_the_repository_passes_every_check() -> None:
    assert {name: bad for name, bad in check.run() if bad} == {}
