"""Command line: `par run`, `par report`, `par cases`.

Exit codes of `par run`: 0 no fault found, 1 at least one fault, 2 wrong
settings or arguments, 3 refused for safety, 4 the test environment did not
start, 5 unexpected error in the tool. Only 0 and 1 mean that the cases ran.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import traceback
from pathlib import Path

from .config import ConfigError, SafetyError, load


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="par", description="Paid Access Review")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="start the app locally and run cases")
    r.add_argument("config", help="paid-access-review.yaml")
    r.add_argument("--cases", nargs="*", help="case ids or groups, e.g. A B C1 (default: all)")
    r.add_argument("--out", default="par-results", help="output directory")
    r.add_argument("--env", action="append", default=[], metavar="KEY=VALUE",
                   help="variable passed to docker compose (repeatable)")
    r.add_argument("--label", default="")
    r.add_argument("--keep", action="store_true", help="leave containers running for inspection")

    rep = sub.add_parser("report", help="write report.html from results.json")
    rep.add_argument("results", nargs="+", help="one or more results.json")
    rep.add_argument("--out", default="report.html")
    rep.add_argument("--anonymize", action="store_true", help="hide app name, emails and ids")

    sub.add_parser("cases", help="list the cases")

    args = ap.parse_args(argv)
    if args.cmd == "cases":
        from .cases import CASES
        for c in CASES:
            print(f"{c.id}\t{c.title_en}\t{c.title_ar}")
        return 0
    if args.cmd == "run":
        from .env import EnvError
        from .runner import run_cases, summary
        try:
            cfg = load(args.config)
        except ConfigError as e:
            print(f"settings error: {e}", file=sys.stderr)
            return 2
        bad = [kv for kv in args.env if "=" not in kv]
        if bad:
            print(f"--env needs KEY=VALUE, got: {', '.join(bad)}", file=sys.stderr)
            return 2
        env = dict(kv.split("=", 1) for kv in args.env)
        try:
            doc = asyncio.run(run_cases(cfg, Path(args.out), args.cases, env, args.label, args.keep))
        except SafetyError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 3
        except ConfigError as e:
            print(f"settings error: {e}", file=sys.stderr)
            return 2
        except EnvError as e:
            print(f"could not start the test environment: {e}", file=sys.stderr)
            return 4
        except Exception:  # an uncaught error would exit with 1, which means "fault found"
            traceback.print_exc()
            return 5
        print(json.dumps(summary(doc)))
        for c in doc["cases"]:
            extra = f" ({c['points_bug']} of {c['points_total']} stop points)" if c["points_total"] else ""
            print(f"{c['id']:4} {c['verdict']:15} {c['title_en']}{extra}")
        return 1 if any(c["verdict"] == "bug" for c in doc["cases"]) else 0
    if args.cmd == "report":
        from .report import write_report
        try:
            docs = [json.loads(Path(p).read_text()) for p in args.results]
        except (OSError, json.JSONDecodeError) as e:
            print(f"cannot read the results: {e}", file=sys.stderr)
            return 2
        if not any(d.get("cases") for d in docs):
            print("the results hold no cases, so there is nothing to report", file=sys.stderr)
            return 2
        for p in write_report(docs, Path(args.out), anonymize=args.anonymize):
            print(p)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
