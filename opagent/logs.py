# Copied from halden-factory (Week 2, ours): factory/logs.py. Changed: append() always redacts; secrets are also
# found by value and by pattern, not only by field name; the HTTP front door's logger is gone.
"""Append-only JSONL logs that cannot leak a secret.

``append`` redacts every record itself, so no caller can forget to. A secret is recognised three ways:
  - by field name: token, api_key, authorization, anything ending in _token, _secret ...
  - by container: every id-like string under door_tokens, credentials ... (addresses and dates stay readable)
  - by value: a value seen once as a secret (or given to ``remember_secret``) is removed from every later string,
    error messages included. Bearer headers and well-known key shapes are removed even when never seen before.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_KNOWN: set[str] = set()  # secret values seen in this process; never written anywhere
_MIN_KNOWN = 12  # shorter values could be ordinary words

SECRET_KEYS = {"token", "api_key", "apikey", "key", "secret", "authorization", "bearer", "credential", "jwt",
               "x-simhours-signature", "webhook-signature", "password"}
CONTAINER = re.compile(r"(tokens|secrets|credentials|api_?keys)$|^world$")  # start_session's world holds the doors
PATTERNS = [
    (re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"(?i)([?&](?:token|key|api_key|access_token|secret)=)[^&\s\"']+"), r"\1<redacted>"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]+\.[\w-]*"), "<redacted jwt>"),
    (re.compile(r"\b(?:sk-[\w-]{16,}|nvapi-[\w-]{16,}|AIza[\w-]{20,})"), "<redacted key>"),
]
READABLE = re.compile(r"^(https?://\S*|\d{4}-\d\d-\d\d\S*)$")


def is_secret_key(name: str) -> bool:
    n = name.lower()
    return n in SECRET_KEYS or n.endswith(("_token", "_secret", "_api_key", "_relay_key", "_password"))


def remember_secret(value: Any) -> None:
    """Remove this value from everything logged from now on."""
    if isinstance(value, str) and len(value) >= _MIN_KNOWN and not value.startswith("<redacted"):
        _KNOWN.add(re.sub(r"(?i)^bearer\s+", "", value))


def _hide(value: str) -> str:
    return value if value.startswith("<redacted") else f"<redacted len={len(value)}>"


def scrub(text: str) -> str:
    """``text`` without any known secret value or key-shaped string."""
    for v in sorted(_KNOWN, key=len, reverse=True):
        if v in text:
            text = text.replace(v, "<redacted>")
    for pat, sub in PATTERNS:
        text = pat.sub(sub, text)
    return text


def _walk(value: Any, mode: str, learn: bool) -> Any:
    """mode: "" ordinary; "all" under a secret field; "some" under a container of secrets."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            name = str(k)
            sub = "all" if mode == "all" or is_secret_key(name) else \
                "some" if mode == "some" or CONTAINER.search(name.lower()) else ""
            # a bare "key" is hidden but not learnt: it may be an ordinary word that other lines need
            out[k] = v if learn and name.lower() == "key" and isinstance(v, str) else _walk(v, sub, learn)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk(v, mode, learn) for v in value]
    if isinstance(value, str):
        if mode == "all" and value or \
                mode == "some" and len(value) >= _MIN_KNOWN and " " not in value and not READABLE.match(value):
            if learn:
                remember_secret(value)
            return _hide(value)
        return value if learn else scrub(value)
    return _hide(str(value)) if mode == "all" and value and not isinstance(value, bool) else value


def redact(value: Any) -> Any:
    """A copy of ``value`` with every secret replaced by a marker (a secret field's marker keeps its length)."""
    _walk(value, "", True)  # learn first, so a secret is also removed from strings that come before it
    return _walk(value, "", False)


def append(path: Path, record: dict[str, Any]) -> None:
    """Add one line to a JSONL file. The record is redacted here, whatever the caller did."""
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = redact(json.loads(json.dumps({"ts": round(time.time(), 3), **record}, default=str)))
    line = json.dumps(clean, ensure_ascii=False)
    with _LOCK, path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
