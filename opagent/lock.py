"""One process at a time: two harnesses would answer the same inbox and act twice.

The operating system holds the lock (a locked byte of the file), so it disappears with the process that had it, even
after a crash or a power cut: a stale lock file is never a problem. The PID inside is only for the error message.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


class AlreadyRunning(RuntimeError):
    pass


class SingleInstance:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fd: int | None = os.open(path, os.O_RDWR | os.O_CREAT)
        try:
            _lock(self.fd)
        except OSError:
            os.lseek(self.fd, 1, os.SEEK_SET)
            pid = os.read(self.fd, 20).decode(errors="replace").strip()
            os.close(self.fd)
            self.fd = None
            raise AlreadyRunning(f"already running (PID {pid or 'unknown'}); lock file {path}") from None
        os.ftruncate(self.fd, 1)
        os.lseek(self.fd, 1, os.SEEK_SET)
        os.write(self.fd, str(os.getpid()).encode())

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)  # closing gives the lock back
            self.fd = None


def _lock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # byte 0; the PID is kept from byte 1 on, which stays readable
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
