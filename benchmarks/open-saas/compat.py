"""Make an older Open SaaS commit build with the Wasp 0.27.0 binary that GitHub serves today.

The v0.27.0 release binary checks some package versions and expects Wasp's
later API (HttpError from "wasp/errors", Node 26 types). Commits from before
Dec 2026 fail to build with it, and no older 0.27 binary is published. This
script applies the same mechanical changes Open SaaS itself made in #787
(6924d2d) and later version bumps. It refuses to touch the Stripe payment
logic: any change under src/payment/stripe, or to any payment file other than
an import line, stops the build. Every change is printed, and recorded by
build.sh in compat.log. See docs/decisions.md (D-004).

    python3 compat.py <app-dir>
"""

import json
import re
import sys
from pathlib import Path

app = Path(sys.argv[1])
changes: list[str] = []

pkg_path = app / "package.json"
pkg = json.loads(pkg_path.read_text())
dev = pkg.setdefault("devDependencies", {})
deps = pkg.setdefault("dependencies", {})
# Versions the binary insists on (it names each one in its build error).
REQUIRED = {"@types/node": "^26.0.0", "vite": "^8.4.4", "react-router": "^8.5.3"}
for section in (deps, dev):
    for name, version in REQUIRED.items():
        if name in section and section[name] != version:
            changes.append(f"package.json: {name} {section[name]} -> {version}")
            section[name] = version
if "vitest" in dev:
    changes.append(f"package.json: removed vitest {dev.pop('vitest')} (Wasp 0.27 no longer bundles it)")
pkg_path.write_text(json.dumps(pkg, indent=2) + "\n")

IMPORT = re.compile(r'import\s*\{([^}]*)\}\s*from\s*"wasp/server";', re.S)


def fix_imports(text: str) -> str:
    def repl(m: re.Match) -> str:
        names = [n.strip() for n in m.group(1).split(",") if n.strip()]
        if "HttpError" not in names:
            return m.group(0)
        rest = [n for n in names if n != "HttpError"]
        out = 'import { HttpError } from "wasp/errors";'
        if rest:
            out += "\nimport { " + ", ".join(rest) + ' } from "wasp/server";'
        return out
    return IMPORT.sub(repl, text)


for f in sorted((app / "src").rglob("*.ts*")):
    rel = f.relative_to(app).as_posix()
    old = f.read_text()
    new = fix_imports(old)
    if "HttpError" in new and 'from "wasp/errors"' in new:
        new = re.sub(r"\berror\.statusCode\b", "error.status", new)
    if rel == "src/vite-env.d.ts":
        new = new.replace('import "@testing-library/jest-dom";', "")
    if new == old:
        continue
    if rel.startswith("src/payment/stripe/"):
        sys.exit(f"compat.py: refusing to change {rel}")
    if rel.startswith("src/payment/"):
        changed = [l for l in set(old.splitlines()) ^ set(new.splitlines()) if l.strip()]
        if any(not (l.lstrip().startswith(("import", "}", "env", "HttpError", "type "))
                    or "status" in l) for l in changed):
            sys.exit(f"compat.py: change to {rel} is more than an import line: {changed}")
    f.write_text(new)
    changes.append(f"{rel}: removed the jest-dom type import (Wasp 0.27 dropped Vitest)"
                   if rel == "src/vite-env.d.ts" else f"{rel}: HttpError import moved to wasp/errors")

print("\n".join(changes) if changes else "no changes")
