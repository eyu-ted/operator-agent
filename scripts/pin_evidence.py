"""Write registry/evidence/<commit>.json: each evidence file's git hash and the words our entries quote from it.

It lets the registry check its claims on a machine that does not hold the delivery-harness repository. Run it again after
changing a claim: ``.venv/Scripts/python scripts/pin_evidence.py``. It refuses a quote that is not in the file.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from opagent.evidence import Evidence, plain  # noqa: E402


def pin(directory: Path) -> dict[str, dict[str, Any]]:
    evidence, out = Evidence(directory), {}
    for path in sorted((directory / "products").glob("*.yaml")):
        entry = yaml.safe_load(path.read_text(encoding="utf-8"))
        base = entry["evidence_base"]
        if base["kind"] != "git":
            continue
        pinned = out.setdefault(base["commit"], {"url": base["url"], "commit": base["commit"], "files": {}})
        for item in [*entry["claims"], *entry["limits"]]:
            ev = item.get("evidence")
            for file in [ev["file"], *ev.get("also", [])] if ev else []:
                text = evidence.git_file(base, file)
                if text is None:
                    raise SystemExit(f"{path.name} {item['id']}: no {file} at {base['commit']}")
                held = pinned["files"].setdefault(file, {"git_hash": _hash(directory, base, file), "quotes": []})
                for quote in ev["quotes"] if file == ev["file"] else []:
                    if plain(quote) not in plain(text):
                        raise SystemExit(f"{path.name} {item['id']}: {file} does not say {quote!r}")
                    if quote not in held["quotes"]:
                        held["quotes"].append(quote)
    return out


def _hash(directory: Path, base: dict[str, Any], file: str) -> str:
    repo = (directory.parent / base["path"]).resolve()
    return subprocess.run(["git", "-C", str(repo), "rev-parse", f"{base['commit']}:{file}"], capture_output=True, text=True,
                          check=True).stdout.strip()


if __name__ == "__main__":
    for commit, pinned in pin(ROOT / "registry").items():
        target = ROOT / "registry" / "evidence" / f"{commit}.json"
        target.write_text(json.dumps(pinned, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{target.name}: {len(pinned['files'])} files")
