# Copied from halden-factory (Week 2, ours): factory/config.py. Changed: operator settings and model roles.
"""Settings, read once from the environment (and from ``.env`` in the repo root, if present).

Secrets only ever come from here. They are left out of repr() and registered with the log redactor.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from opagent import logs

ROOT = Path(__file__).resolve().parent.parent

AGENT_NAME = "operator-agent"
AGENT_VERSION = "0.1.0"

# The exact model ids the Week 2 code used.
HAIKU = "openrouter:anthropic/claude-haiku-5.5"
GEMINI = "gemini:gemini-3.5-flash-lite"
NEMOTRON = "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"

# Who plays each role, first choice first; the next one takes over when a model gives up.
# MODEL_<ROLE> in the environment replaces a role's whole list (same form, comma separated).
MODEL_ROLES: dict[str, tuple[str, ...]] = {
    "writer": (HAIKU, GEMINI),  # text a prospect reads
    "reader": (HAIKU, GEMINI),  # turns the owner's pages and answers into entries: few calls, and each one matters
    "sorter": (GEMINI, NEMOTRON),  # classification and short summaries
    "simulator": (NEMOTRON, GEMINI),  # plays prospects in our own market; NVIDIA first keeps Gemini's quota for sorting
}


def load_dotenv(path: Path) -> None:
    """A tiny .env reader: KEY=VALUE lines, # comments. Never overrides a variable already set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and not os.environ.get(key):
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    relay_url: str = ""
    relay_key: str = field(default="", repr=False)
    relay_pollers: int = 1
    data_dir: Path = ROOT / "data"  # git-ignored: SQLite, raw logs


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    env = os.environ
    for name, value in env.items():
        if logs.is_secret_key(name):
            logs.remember_secret(value)
    return Settings(
        relay_url=env.get("SIMHOURS_RELAY_URL", ""),
        relay_key=env.get("SIMHOURS_RELAY_KEY", ""),
        relay_pollers=int(env.get("RELAY_POLLERS") or "1"),
        data_dir=Path(env.get("OPAGENT_DATA_DIR") or ROOT / "data"),
    )
