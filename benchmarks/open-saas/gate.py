"""Does the tool tell the before-fix and after-fix commits apart?

For each public Open SaaS issue, run the matching cases three times on the
commit before the fix and three times on the commit after it. The gate passes
for an issue only if every "before" run reports a bug in the matching case and
every "after" run reports no bug there.

    uv run python benchmarks/open-saas/gate.py run            # builds must exist
    uv run python benchmarks/open-saas/gate.py run 88b221e    # one commit only
    uv run python benchmarks/open-saas/gate.py summary        # re-derive gate.json

Raw results: results/open-saas/<commit>/run-<n>.json
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from paid_access_review.config import load  # noqa: E402
from paid_access_review.runner import run_cases  # noqa: E402

WORK = Path(os.environ.get("PAR_WORK", Path.home() / ".cache/paid-access-review"))
RESULTS = ROOT / "results" / "open-saas"
RUNS = 3

# Every commit by its full SHA. The short ids name images, build directories
# and results; a build is used only when its commit.txt holds this full SHA.
PINS = {
    "88b221e": "88b221e274d87c148bcb4cdd3db12cbb1b6b997e",
    "7a97e01": "7a97e012e4aefeef74cc26fe572b30ebc04a019d",
    "5f5dd77": "5f5dd77403b97952f6b3c3ff2131d1e9eea03f1f",
    "1793ce9": "1793ce9f58c4690034e19d1548e6de8e4cc13154",
    "147f868": "147f8683acd30a21deaacefe94327436ea3f02d8",
    "3ec9874": "3ec98745d937a5208895df15c64c17563675169f",
    "754e3fb": "754e3fbc534acc4d91ce5af6faf8fdc8699c6539",
}

ISSUES = [
    {"issue": 735, "url": "https://github.com/wasp-lang/open-saas/issues/735",
     "title": "duplicate delivery doubles credits", "before": "88b221e", "after": "7a97e01",
     "after_kind": "merged fix", "cases": ["B1", "B2"]},
    {"issue": 748, "url": "https://github.com/wasp-lang/open-saas/issues/748",
     "title": "reverse order brings back a canceled subscription", "before": "5f5dd77",
     "after": "1793ce9", "after_kind": "merged fix", "cases": ["B5"]},
    {"issue": 796, "url": "https://github.com/wasp-lang/open-saas/issues/796",
     "title": "a crash loses credits", "before": "147f868", "after": "3ec9874",
     "after_kind": "proposed fix (PR #802, open)", "cases": ["C1"]},
]


def commits():
    for i in ISSUES:
        yield i["before"], i["cases"]
        yield i["after"], i["cases"]


async def run_all(only: list[str]):
    cfg = load(ROOT / "benchmarks/open-saas/paid-access-review.yaml")
    for commit, cases in commits():
        if only and commit not in only:
            continue
        schema = WORK / "builds" / f"os-{commit}" / "schema.sql"
        built = WORK / "builds" / f"os-{commit}" / "commit.txt"
        if not schema.exists() or not built.exists():
            raise SystemExit(f"no build for {commit}: run benchmarks/open-saas/build.sh {PINS[commit]}")
        if built.read_text().strip() != PINS[commit]:
            raise SystemExit(f"build os-{commit} is {built.read_text().strip()}, expected {PINS[commit]}")
        for n in range(1, RUNS + 1):
            out = WORK / "runs" / f"gate-{commit}-{n}"
            doc = await run_cases(cfg, out, cases,
                                  {"OPENSAAS_COMMIT": commit, "OPENSAAS_SCHEMA": str(schema)},
                                  label=f"open-saas {commit} run {n}")
            dest = RESULTS / commit / f"run-{n}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            doc["commit"] = (WORK / "builds" / f"os-{commit}" / "commit.txt").read_text().strip()
            compat = WORK / "builds" / f"os-{commit}" / "compat.log"
            doc["build_changes"] = compat.read_text().splitlines() if compat.exists() else []
            dest.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
            print(commit, n, {c["id"]: c["verdict"] for c in doc["cases"]}, flush=True)


def summary() -> dict:
    out = {"runs_per_commit": RUNS, "issues": []}
    for i in ISSUES:
        row = dict(i, before_runs=[], after_runs=[])
        for side in ("before", "after"):
            for n in range(1, RUNS + 1):
                p = RESULTS / i[side] / f"run-{n}.json"
                if not p.exists():
                    row[f"{side}_runs"].append(None)
                    continue
                doc = json.loads(p.read_text())
                by_id = {c["id"]: c for c in doc["cases"]}
                row[f"{side}_runs"].append({
                    cid: {"verdict": by_id[cid]["verdict"] if cid in by_id else "missing",
                          "points": f"{by_id[cid]['points_bug']} of {by_id[cid]['points_total']}"
                          if cid in by_id and by_id[cid]["points_total"] else None}
                    for cid in i["cases"]})
        before_bug = all(r and any(v["verdict"] == "bug" for v in r.values()) for r in row["before_runs"])
        after_ok = all(r and all(v["verdict"] == "ok" for v in r.values()) for r in row["after_runs"])
        row["tells_apart"] = before_bug and after_ok
        out["issues"].append(row)
    out["gate_passed"] = all(r["tells_apart"] for r in out["issues"])
    (RESULTS / "gate.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if cmd == "pins":
        print("\n".join(PINS.values()))
        sys.exit(0)
    if cmd == "run":
        asyncio.run(run_all(sys.argv[2:]))
        if sys.argv[2:]:
            sys.exit(0)  # one side of a pair; `summary` compares them later
    s = summary()
    for r in s["issues"]:
        print(f"#{r['issue']}: tells apart = {r['tells_apart']}")
    print("gate passed" if s["gate_passed"] else "GATE NOT PASSED")
    sys.exit(0 if s["gate_passed"] else 1)
