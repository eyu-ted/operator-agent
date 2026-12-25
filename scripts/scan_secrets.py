"""Before every push: no value from any .env, no key-shaped string and no real e-mail address in a file git would publish."""
import pathlib
import re
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[1]
values = set()
for env in (root / ".env", root.parents[1] / "delivery-harness" / ".env"):
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            value = value.strip().strip("\"'")
            if re.search(r"KEY|SECRET|TOKEN|PASSWORD", name) and not line.startswith("#") and len(value) >= 12:
                values.add(value)
shapes = re.compile(r"swrelay\.v1\.[\w-]{6,}\.[\w-]{12,}|whsec_[\w+/=]{16,}|sk-[\w-]{20,}|nvapi-[\w-]{20,}|AIza[\w-]{30,}|"
                    r"eyJ[\w-]{15,}\.[\w-]{15,}\.[\w-]{10,}")
mail = re.compile(r"[\w.+-]+@(?:gmail|yahoo|outlook|hotmail|10academy)\.\w+", re.I)
files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True, text=True,
                       check=True).stdout.splitlines()
bad = []
for name in files:
    path = root / name
    if not path.is_file():
        continue
    text = path.read_text(encoding="utf-8", errors="ignore")
    if any(v in text for v in values):
        bad.append(f"{name}: a value from .env")
    if shapes.search(text):
        bad.append(f"{name}: a key-shaped string")
    if mail.search(text):
        bad.append(f"{name}: a personal e-mail address")
print(f"{len(files)} files, {len(values)} secret values compared, {len(bad)} problems")
print("\n".join(bad))
sys.exit(bool(bad))
