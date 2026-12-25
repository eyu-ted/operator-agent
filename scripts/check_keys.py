"""One tiny live call per model provider: which keys work, and what it cost. ``python scripts/check_keys.py``

Prints statuses and figures only, never a key. The calls land in data/raw/key_check.jsonl (git-ignored).
"""

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opagent import logs  # noqa: E402
from opagent.config import GEMINI, HAIKU, NEMOTRON, load_settings  # noqa: E402
from opagent.models import OPENROUTER_URL, ModelError, ModelHub, scope  # noqa: E402

FIGURES = ("limit", "limit_remaining", "limit_reset", "usage", "usage_daily", "usage_weekly", "usage_monthly",
           "is_free_tier", "expires_at", "total_credits", "total_usage")


async def main() -> int:
    settings = load_settings()
    hub = ModelHub(settings.data_dir / "raw" / "key_check.jsonl", max_attempts=2)
    failed = 0
    with scope("key-check"):
        for model in (GEMINI, NEMOTRON, HAIKU):
            try:
                r = await hub.chat(model, "Reply with the single word: ok", max_tokens=64, purpose="key check")
                print(f"{model}: WORKS  answer={r.text[:20]!r} tokens={r.tokens_in}+{r.tokens_out} "
                      f"list=${r.cost_usd:.8f} billed={r.billed_usd} {r.latency_s}s")
            except ModelError as exc:
                failed += 1
                print(f"{model}: FAILED  {logs.scrub(str(exc))[:300]}")
    print("ledger:", hub.usage_of("key-check"))
    if "openrouter" in hub.endpoints:
        head = {"authorization": f"Bearer {hub.endpoints['openrouter'].api_key}"}
        for path in ("/key", "/credits"):
            try:
                r = await hub.http.get(OPENROUTER_URL + path, headers=head)
                data = r.json().get("data") or {}
                print(f"openrouter {path}: HTTP {r.status_code}", {k: data[k] for k in FIGURES if k in data})
            except (httpx.HTTPError, ValueError) as exc:
                print(f"openrouter {path}: {type(exc).__name__}")
    await hub.aclose()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
