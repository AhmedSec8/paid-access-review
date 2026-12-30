"""Command line: `par check`, `par run`, `par report`, `par cases`.

Exit codes of `par run`: 0 every case ran and found no fault, 1 at least one
fault that is not listed under `accepted`, 2 wrong settings or arguments, or
settings that do not fit the app, 3 refused for safety, 4 the test environment
did not start, 5 unexpected error in the tool, 6 no fault, but a case could not
run. `par check` uses 0 and 2 to 5. Stopped from outside: 130 by Ctrl+C, 143 by
SIGTERM, and the containers are removed first.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import traceback
from pathlib import Path

from . import __version__
from .config import ConfigError, SafetyError, load


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="par", description="Paid Access Review")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    k = sub.add_parser("check", help="start the app and make one normal purchase, to see that the settings fit")
    k.add_argument("config", help="paid-access-review.yaml")
    k.add_argument("--out", default="par-results", help="output directory")
    k.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="variable passed to docker compose (repeatable)")

    r = sub.add_parser("run", help="start the app locally and run cases")
    r.add_argument("config", help="paid-access-review.yaml")
    r.add_argument("--cases", nargs="*", help="case ids or groups, e.g. A B C1 (default: all)")
    r.add_argument("--out", default="par-results", help="output directory")
    r.add_argument("--env", action="append", default=[], metavar="KEY=VALUE",
                   help="variable passed to docker compose (repeatable)")
    r.add_argument("--label", default="")
    r.add_argument("--keep", action="store_true", help="after the cases, keep the app running until Ctrl+C, to look at it")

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
    if args.cmd in ("run", "check"):
        from .env import EnvError
        from .runner import outcome, run_cases, summary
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
        began = time.monotonic()

        def tell(text: str):
            passed = int(time.monotonic() - began)
            print(f"[{passed // 60}:{passed % 60:02}] {text}", file=sys.stderr, flush=True)
        try:
            if args.cmd == "check":
                doc = asyncio.run(run_cases(cfg, Path(args.out), compose_env=env, only_check=True, tell=tell))
            else:
                doc = asyncio.run(run_cases(cfg, Path(args.out), args.cases, env, args.label, args.keep, tell=tell))
        except SafetyError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 3
        except ConfigError as e:
            print(f"settings error: {e}", file=sys.stderr)
            return 2
        except EnvError as e:
            print(f"could not start the test environment: {e}", file=sys.stderr)
            return 4
        except (KeyboardInterrupt, asyncio.CancelledError) as e:
            print("stopped before the end; the containers have been removed", file=sys.stderr)
            return 130 if isinstance(e, KeyboardInterrupt) else 143
        except Exception:  # an uncaught error would exit with 1, which means "fault found"
            traceback.print_exc()
            return 5
        for w in doc["warnings"]:
            print(f"note: {w}", file=sys.stderr)
        if stopped := doc.get("stopped"):
            if stopped["log"]:
                print("the app's log ends with:\n  " + "\n  ".join(stopped["log"].splitlines()[-15:]), file=sys.stderr)
            print(f"nothing was checked: {stopped['reason']}", file=sys.stderr)
            return 2
        if args.cmd == "check":
            print(f"ready: {', '.join(doc['services'])} started, and a normal purchase gave the customer what it buys")
            return 0
        print(json.dumps(summary(doc)))
        accepted = doc["accepted"]
        for c in doc["cases"]:
            extra = f" ({c['points_bug']} of {c['points_total']} stop points)" if c["points_total"] else ""
            extra += " [accepted]" if c["verdict"] == "bug" and c["id"] in accepted else ""
            print(f"{c['id']:4} {c['verdict']:15} {c['title_en']}{extra}")
            if c["could_not_run"]:
                why = next((r for k in reversed(c["checks"]) for r in k["reasons"]), "")
                print(f"     could not run: {why[:300]}")
        for cid in accepted:
            if any(c["id"] == cid and c["verdict"] == "ok" for c in doc["cases"]):
                print(f"note: {cid} is listed under `accepted` and shows no fault any more")
        result = outcome(doc)
        if result == "incomplete":
            n = sum(c["could_not_run"] for c in doc["cases"])
            print(f"incomplete: {n} of {len(doc['cases'])} cases could not run, so this is not a clean result", file=sys.stderr)
        return {"clean": 0, "fault": 1, "nothing": 2, "incomplete": 6}[result]
    if args.cmd == "report":
        from .report import write_report
        try:
            docs = [json.loads(Path(p).read_text()) for p in args.results]
        except (OSError, json.JSONDecodeError) as e:
            print(f"cannot read the results: {e}", file=sys.stderr)
            return 2
        if not any(d.get("cases") or d.get("stopped") for d in docs):
            print("the results hold no cases, so there is nothing to report", file=sys.stderr)
            return 2
        for p in write_report(docs, Path(args.out), anonymize=args.anonymize):
            print(p)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
