"""The command line: the owner's stop and resume, and a harness that ends with its run."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

import opagent.__main__ as cli
from opagent.config import Settings
from opagent.store import Store


def test_the_owner_can_stop_and_resume_while_a_harness_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda: Settings("https://relay.example", "k" * 20, data_dir=tmp_path))
    lock, running = cli.SingleInstance(tmp_path / "opagent.lock"), Store(tmp_path / "opagent.sqlite3")
    assert cli.main([]) == 3 and "already running" in capsys.readouterr().out
    assert cli.main(["--stop"]) == 0 and running.stopped("any")
    assert cli.main(["--resume"]) == 0 and not running.stopped("any")
    running.close()
    lock.release()


async def test_the_harness_ends_with_the_run_or_with_a_stop_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Worker:
        wait_s = 0.0

        def __init__(self, door: Any, *a: Any, **kw: Any) -> None:
            self.inflight: dict[str, Any] = {}
            self.stopping, self.door = False, door

        async def run(self) -> None:
            if not (tmp_path / "STOP").exists():
                self.door.handler._end("run_ended")
            while not self.stopping:
                await asyncio.sleep(0.01)

        async def stop(self) -> None:
            self.stopping = True

    monkeypatch.setattr(cli, "RelayWorker", Worker)
    settings, store = Settings("u", "k", data_dir=tmp_path), Store(tmp_path / "s.sqlite3")
    assert await asyncio.wait_for(cli.serve(settings, store, stay=False, grace_s=0), 10) == "run ended: run_ended"
    (tmp_path / "STOP").write_text("")
    assert await asyncio.wait_for(cli.serve(settings, store, stay=False, grace_s=0), 10) == "STOP file"
    store.close()
