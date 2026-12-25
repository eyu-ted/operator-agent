"""Does the evidence say it? A claim is accepted only when the words it quotes are really in the file it names.

Three kinds of evidence:
  git     files of a repository at one commit. Read with ``git show``, so later edits do not count. On a machine without
          that repository the pinned copy in registry/evidence/ is used (made by scripts/pin_evidence.py): it holds each
          file's hash and only the quoted words.
  folder  files next to the registry
  pages   the text the entry was made from (the market's policy pages)
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any


def plain(text: str) -> str:
    """The same words with every run of white space as one blank, so a line break does not hide a quote."""
    return re.sub(r"\s+", " ", text).strip()


class Evidence:
    def __init__(self, registry_dir: Path) -> None:
        self.dir = registry_dir
        self._seen: dict[tuple[str, str], str | None] = {}  # (commit, file) never changes, so it is read once

    def git_file(self, base: dict[str, Any], file: str) -> str | None:
        key = (base["commit"], file)
        if key not in self._seen:
            repo = (self.dir.parent / base["path"]).resolve()
            got = subprocess.run(["git", "-C", str(repo), "show", f"{base['commit']}:{file}"], capture_output=True,
                                 check=False) if repo.is_dir() else None
            self._seen[key] = got.stdout.decode("utf-8", "replace") if got and got.returncode == 0 else None
        return self._seen[key]

    def has_repo(self, base: dict[str, Any]) -> bool:
        return self.git_file(base, "README.md") is not None

    def problems(self, entry: dict[str, Any], source_text: str) -> list[str]:
        """Everything in a product entry that its evidence does not show."""
        base, out = entry["evidence_base"], []
        pinned = self._pinned(base) if base["kind"] == "git" and not self.has_repo(base) else None
        for item in [*entry["claims"], *(x for x in entry["limits"] if x.get("evidence"))]:
            ev = item["evidence"]
            for file in [ev["file"], *ev.get("also", [])]:
                quotes = ev["quotes"] if file == ev["file"] else []
                text = self._text(base, file, source_text, pinned)
                if text is None:
                    out.append(f"{item['id']}: there is no evidence file {file}")
                    continue
                out += [f"{item['id']}: {file} does not say {q!r}" for q in quotes if plain(q) not in plain(text)]
        return out

    def _text(self, base: dict[str, Any], file: str, source_text: str, pinned: dict[str, Any] | None) -> str | None:
        if base["kind"] == "pages":  # an evidence id counts only if the page itself names it
            return source_text if re.search(rf"(?<![\w-]){re.escape(file)}(?![\w-])", source_text) else None
        if base["kind"] == "folder":
            root = (self.dir / base["path"]).resolve()
            path = (root / file).resolve()
            return path.read_text(encoding="utf-8") if path.is_file() and path.is_relative_to(root) else None
        if pinned is not None:
            held = pinned["files"].get(file)
            return " \n ".join(held["quotes"]) if held else None
        return self.git_file(base, file)

    def _pinned(self, base: dict[str, Any]) -> dict[str, Any]:
        path = self.dir / "evidence" / f"{base['commit']}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"files": {}}
