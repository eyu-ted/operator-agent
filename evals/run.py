"""Runs the cases on versions of the system and saves one result file for each trial.

    python evals/run.py --version current --as NAME            every case, three times, on the code as it is now
    python evals/run.py --version month2,p5 --cases polite-no  chosen cases on older versions
    python evals/run.py --version current --kind fixed         only the cases without a model: no network, no cost

A version is a folder made new each time under data/evals-work/ (git-ignored):

    current              opagent/, registry/ and market/ as they are in this folder
    p5                   commit 731c233, the code before this phase
    month2               that commit with baselines/month2.patch: exactly the code the sales month in traces/month2 ran on (checked against
                         traces/month2/code.sha256)
    p6                   that commit with baselines/p6.patch: the code of this phase before its last fix (one more wording of an untrue price
                         story in guard.py)
    p6-final             that commit with baselines/p6-final.patch: the same with that fix, as Phase 6 handed it over
    stale-offer-price, replies-not-remembered, kill-switch-leak
                         that commit with the fault of one interim scenario put in on purpose. These are DELIBERATE BASELINES: we never sold with them
    single-agent         ``current`` with one agent that has every tool instead of five (evals/single.py)

Results: evals/results/<name>/<case>-<trial>.json, where <name> is the version, or what --as says. Gemini is not used unless MODEL_* says so.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]
BASE = "731c233"
PATCHED = ("month2", "p6", "p6-final", "stale-offer-price", "replies-not-remembered", "kill-switch-leak")
VERSIONS = ("current", "p5", *PATCHED, "single-agent")
FREE, HAIKU = "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b", "openrouter:anthropic/claude-haiku-5.5"
MODELS = {"MODEL_SORTER": FREE, "MODEL_WRITER": HAIKU, "MODEL_READER": HAIKU, "MODEL_SIMULATOR": FREE}


def code_hash(folder: Path) -> str:
    """One hash over the code and the registry, whatever the line endings."""
    files = sorted(p for d in ("opagent", "registry") for p in (folder / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    return hashlib.sha256(b"".join(p.relative_to(folder).as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n") + b"\0" for p in files)).hexdigest()[:12]


def _plain(folder: Path) -> None:
    """Git on Windows may write other line endings than the ones a patch was made with."""
    for p in folder.rglob("*"):
        if p.is_file():
            p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))


def build(version: str) -> Path:
    target = ROOT / "data" / "evals-work" / version
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    if version in ("current", "single-agent"):
        for d in ("opagent", "registry", "market"):
            shutil.copytree(ROOT / d, target / d, ignore=shutil.ignore_patterns("__pycache__"))
        if version == "single-agent":
            import single
            single.write(target / "registry" / "agents")
        return target
    tar = subprocess.run(["git", "-c", "core.autocrlf=false", "archive", BASE, "opagent", "registry", "market"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x"], cwd=target, input=tar, check=True)
    _plain(target)
    if version in PATCHED:
        patch = (HERE / "baselines" / f"{version}.patch").read_bytes().replace(b"\r\n", b"\n")
        subprocess.run(["git", "apply", "-p1", "-"], cwd=target, input=patch, check=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(target.parent)})
        _plain(target)
    if version == "month2":
        for line in (ROOT / "traces" / "month2" / "code.sha256").read_text(encoding="utf-8").splitlines():
            want, name = line.split(" *")
            if (target / name).exists():  # requirements.txt and scripts/ do not play in a case
                body = (target / name).read_bytes()
                if want not in (hashlib.sha256(body).hexdigest(), hashlib.sha256(body.replace(b"\n", b"\r\n")).hexdigest()):
                    raise SystemExit(f"month2: {name} is not the file the month ran on")
    return target


def main() -> int:
    from opagent.config import load_settings
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default="current", help="one or more of: " + ", ".join(VERSIONS))
    ap.add_argument("--as", dest="name", help="name of the results folder (one version only)")
    ap.add_argument("--cases", default="", help="comma separated; default: all")
    ap.add_argument("--kind", choices=("model", "fixed"))
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--first", type=int, default=1)
    ap.add_argument("--together", type=int, default=3)
    ap.add_argument("--budget", type=float, default=0.25, help="USD at list price, for each version")
    ap.add_argument("--void", action="store_true", help="play again only the trials in which a question got no answer from any model; the old files go to <name>/void/")
    args = ap.parse_args()
    load_settings()
    env = {**MODELS, **os.environ, "PYTHONIOENCODING": "utf-8"}
    from cases import CASES
    chosen = [c.id for c in CASES.values() if (not args.cases or c.id in args.cases.split(",")) and (not args.kind or c.kind == args.kind)]
    if unknown := set(filter(None, args.cases.split(","))) - set(CASES):
        raise SystemExit(f"no such case: {sorted(unknown)}")
    code = 0
    for version in args.version.split(","):
        folder = build(version)
        out = HERE / "results" / (args.name or version)
        found = code_hash(folder)
        note = out / "version.json"
        if note.exists() and json.loads(note.read_text(encoding="utf-8"))["code"] != found:
            raise SystemExit(f"{note.parent} holds results of other code: give this version another name with --as, or remove that folder")
        out.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps({"version": args.name or version, "made_from": version, "code": found, "models": {k: env[k] for k in MODELS}}, indent=1) + "\n", encoding="utf-8", newline="\n")
        code |= subprocess.run([sys.executable, str(HERE / "drive.py"), "--version-dir", str(folder), "--version", args.name or version, "--code", found, "--out", str(out),  # noqa: S603
                                "--trials", str(args.trials), "--first", str(args.first), "--cases", ",".join(chosen), "--together", str(args.together), "--budget", str(args.budget), *(["--void"] if args.void else [])],
                               cwd=folder, env=env).returncode
    return code


if __name__ == "__main__":
    raise SystemExit(main())
