"""Virtual time. Sim Hours sends it as text; we keep seconds, so two moments can always be compared."""

from __future__ import annotations

from datetime import UTC, datetime


def seconds(text: str | float | None) -> float | None:
    """ "2026-12-23T09:00:00Z" -> seconds since 1970, or None when it is not a time."""
    if isinstance(text, (int, float)):
        return float(text)
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def text(at: float | None) -> str:
    return "" if at is None else datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_name(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%a %d %b")
