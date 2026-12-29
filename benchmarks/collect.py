"""Copy the results of a full run into `results/`, with the commit it tested.

    uv run python benchmarks/collect.py <out-dir> <app> <build-dir>

`<build-dir>` is the directory the app's build.sh made; its commit.txt holds
the full SHA that was built, and compat.log the changes made to build it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(out_dir: str, app: str, build_dir: str) -> int:
    doc = json.loads((Path(out_dir) / "results.json").read_text())
    build = Path(build_dir)
    doc["commit"] = (build / "commit.txt").read_text().strip()
    compat = build / "compat.log"
    doc["build_changes"] = compat.read_text().splitlines() if compat.exists() else []
    dest = ROOT / "results" / app / doc["commit"][:7] / "full.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    print(dest.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
