"""The raw logs, which Memory.forget does not reach: a person can be taken out of them, and old files can be deleted."""

from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

from opagent.lock import SingleInstance

SPEC = importlib.util.spec_from_file_location("forget_files", Path(__file__).resolve().parents[1] / "scripts" / "forget_files.py")
assert SPEC and SPEC.loader
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def folder(tmp_path: Path) -> Path:
    (tmp_path / "raw" / "runs").mkdir(parents=True)
    rows = [{"from": "wexcombe_ilse", "body": "Please delete everything you have about me."}, {"prompt": "Ilse of Wexcombe Studio writes"},
            {"from": "ostrel_marta", "body": "While we wait, the pilot is fine."}]
    (tmp_path / "raw" / "relay.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (tmp_path / "raw" / "runs" / "world.jsonl").write_text(json.dumps(rows[2]) + "\n", encoding="utf-8")
    return tmp_path


def test_without_yes_nothing_changes(tmp_path: Path) -> None:
    path = folder(tmp_path) / "raw" / "relay.jsonl"
    before = path.read_bytes()
    assert tool.main(["--words", "wexcombe_ilse", "Ilse", "--folder", str(tmp_path)]) == 0 and path.read_bytes() == before


def test_every_line_that_names_the_person_is_blanked_and_no_other(tmp_path: Path) -> None:
    relay = folder(tmp_path) / "raw" / "relay.jsonl"
    other = (tmp_path / "raw" / "runs" / "world.jsonl").read_bytes()
    assert tool.main(["--words", "wexcombe_ilse", "Ilse", "--folder", str(tmp_path), "--yes"]) == 0
    lines = [json.loads(x) for x in relay.read_text(encoding="utf-8").splitlines()]
    assert lines[:2] == [{"forgotten": True}] * 2 and lines[2]["from"] == "ostrel_marta"
    assert (tmp_path / "raw" / "runs" / "world.jsonl").read_bytes() == other
    assert not any("ilse" in p.read_text(encoding="utf-8").lower() for p in tmp_path.rglob("*.jsonl"))


def test_only_old_files_are_deleted(tmp_path: Path) -> None:
    old = folder(tmp_path) / "raw" / "relay.jsonl"
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    assert tool.main(["--older-than", "30", "--folder", str(tmp_path)]) == 0 and old.exists()
    assert tool.main(["--older-than", "30", "--folder", str(tmp_path), "--yes"]) == 0
    assert not old.exists() and (tmp_path / "raw" / "runs" / "world.jsonl").exists()


def test_it_waits_while_the_harness_runs(tmp_path: Path) -> None:
    relay = folder(tmp_path) / "raw" / "relay.jsonl"
    before, lock = relay.read_bytes(), SingleInstance(tmp_path / "opagent.lock")
    try:
        assert tool.main(["--words", "wexcombe_ilse", "--folder", str(tmp_path), "--yes"]) == 1 and relay.read_bytes() == before
    finally:
        lock.release()
