"""Only one harness may answer the inbox; a crashed one leaves nothing in the way."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from opagent.lock import AlreadyRunning, SingleInstance

HOLD = "import sys; from pathlib import Path; from opagent.lock import SingleInstance; " \
       "k = SingleInstance(Path(sys.argv[1])); print('held', flush=True); sys.stdin.read()"


def test_a_second_start_is_refused_and_a_dead_process_is_no_obstacle(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             cwd=Path(__file__).parent.parent)
    try:
        assert other.stdout is not None and other.stdout.readline().strip() == b"held"
        with pytest.raises(AlreadyRunning, match=r"PID \d+"):
            SingleInstance(path)
    finally:
        other.kill()  # a crash: no clean-up runs, the file stays
        other.wait()
        other.communicate()
    assert path.exists()
    lock = SingleInstance(path)
    with pytest.raises(AlreadyRunning, match=str(os.getpid())):
        SingleInstance(path)
    lock.release()
    SingleInstance(path).release()
