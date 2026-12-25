"""The run's door token on disk, so a harness that died can go back into its run.

Allowed by the orchestrator (handoff/PROTOCOL.md) under these terms: one file in the git-ignored data folder, encrypted for
this Windows user (DPAPI, the system's CryptProtectData), deleted when the run ends or the token expires. On another
system nothing is stored: there is no plain-text fallback. The webhook secrets are not kept, because we do not use them.
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from opagent import clock, logs


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name: str, data: bytes) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32  # type: ignore[attr-defined]
    buffer = ctypes.create_string_buffer(data, len(data))
    given, got = _Blob(len(data), buffer), _Blob()
    no_window = 1  # CRYPTPROTECT_UI_FORBIDDEN
    if not getattr(crypt32, name)(ctypes.byref(given), None, None, None, None, no_window, ctypes.byref(got)):
        raise OSError(f"{name} failed")
    try:
        return ctypes.string_at(got.data, got.size)
    finally:
        kernel32.LocalFree(got.data)


class DoorKey:
    """At most one run's doors."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def save(self, session_id: str, doors: list[dict[str, str]], expires_at: Any) -> bool:
        if sys.platform != "win32" or not doors:
            return False
        ends = clock.seconds(expires_at) or time.time() + 8 * 3600  # Sim Hours' longest token life
        plain = json.dumps({"session_id": session_id, "doors": doors, "expires_at": ends}).encode()
        tmp = self.path.with_suffix(".tmp")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(_dpapi("CryptProtectData", plain))
        tmp.replace(self.path)
        return True

    def load(self) -> dict[str, Any] | None:
        """The saved doors, or None. A file that has expired or cannot be read is deleted."""
        if not self.path.is_file() or sys.platform != "win32":
            return None
        try:
            held = json.loads(_dpapi("CryptUnprotectData", self.path.read_bytes()))
        except (OSError, ValueError):
            self.delete()
            return None
        for door in held["doors"]:
            logs.remember_secret(door["token"])
        if held["expires_at"] <= time.time():
            self.delete()
            return None
        return held

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)
