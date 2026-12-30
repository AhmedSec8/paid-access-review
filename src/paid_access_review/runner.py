"""Runs a set of cases in one environment and writes results.json."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import platform
import signal
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .cases import CASES
from .config import Config, ConfigError, safety_scan
from .env import Env
from .judge import Verdict
from .reasons import say
from .session import CaseResult, DeliveryFailed, NotConfigured, NothingChecked, Session


def select(ids: list[str] | None) -> list:
    if not ids:
        return [c for c in CASES]
    want = {i.upper() for i in ids}
    unknown = want - {c.id for c in CASES} - {c.group for c in CASES}
    if unknown:  # a typo must not end as a run that checked nothing and found nothing
        raise ConfigError(f"unknown case or group: {', '.join(sorted(unknown))}; see `par cases`")
    return [c for c in CASES if c.id in want or c.group in want]


async def run_cases(cfg: Config, out_dir: Path, ids: list[str] | None = None,
                    compose_env: dict[str, str] | None = None, label: str = "",
                    keep: bool = False, only_check: bool = False,
                    tell: Callable[[str], None] = lambda text: None) -> dict[str, Any]:
    """only_check: start everything and make one normal purchase, without any case (`par check`).
    tell: gets a line whenever a step is done, because a whole run takes many minutes."""
    safety_scan(cfg)
    cases = select(ids)
    out_dir.mkdir(parents=True, exist_ok=True)
    env = Env(cfg, out_dir / "work", compose_env=compose_env)
    started = dt.datetime.now(dt.timezone.utc)
    results: list[CaseResult] = []
    doc: dict[str, Any] = {
        "tool": "paid-access-review", "version": __version__, "config": cfg.name, "label": label,
        "started": started.isoformat(timespec="seconds"), "host": platform.platform(),
        "policy": cfg.policy, "accepted": cfg.accepted, "cases": [], "environment": [],
    }
    # Ctrl+C already ends the run through `finally`. What a pipeline or `timeout` sends has to do the same, or the
    # containers would stay behind.
    loop, me = asyncio.get_running_loop(), asyncio.current_task()
    assert me
    loop.add_signal_handler(signal.SIGTERM, me.cancel)
    try:
        tell("starting the app")
        await env.start()
        tell("making one normal purchase, to see that the settings fit")
        session = Session(env)
        try:
            await session.preflight()
        except NothingChecked as e:
            doc["stopped"] = {"reason": e.reason, "log": e.log[-3000:]}
        for case in [] if only_check or "stopped" in doc else cases:
            r = CaseResult(case.id, case.group, case.title_en, case.title_ar)
            asked = len(env.stub.requests)

            def cannot(why: str):
                r.checks.append(session.not_tested(None, case.id, why))
                r.could_not_run = True
            try:
                if why := await session.control(r):
                    cannot(say("control_failed", why=why))
                else:
                    await case.fn(session, r)
            except NotConfigured as e:
                r.checks.append(session.not_tested(None, case.id, str(e)))
            except DeliveryFailed as e:
                cannot(str(e))
            except Exception as e:  # report, never hide
                cannot(say("tool", error=repr(e)))
                r.notes.append(traceback.format_exc()[-1500:])
            r.finish()
            unknown = env.stub.unknown_since(asked)
            if unknown:
                r.notes.append(say("stripe", what="; ".join(unknown)))
            if unknown and r.verdict == Verdict.BUG:
                r.verdict, r.could_not_run = Verdict.NOT_TESTED, True
                r.checks.append(session.not_tested(None, case.id, r.notes[-1]))
            r.could_not_run = r.could_not_run or (r.verdict == Verdict.NOT_TESTED and any(
                c.judgement.actual for c in r.checks if not c.info))
            results.append(r)
            doc["cases"] = [x.to_json() for x in results]
            _write(out_dir, doc)
            tell(f"{len(results)} of {len(cases)}: {r.id} {r.verdict.value}")
    finally:
        doc["environment"] = env.log
        doc["background_statements"] = sorted(env.background)
        doc["warnings"] = env.warnings
        doc["services"] = env.plan.all if env.plan else []
        doc["stripe_api_requests"] = len(env.stub.requests) if env.stub else 0
        doc["stripe_api_unknown"] = env.stub.unknown_since(0) if env.stub else []
        doc["emails_sent"] = len(env.smtp.messages) if env.smtp else 0
        doc["finished"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        _write(out_dir, doc)
        if keep and env.web_ips:
            await _hold(env)
        for sig in (signal.SIGINT, signal.SIGTERM):  # an impatient second Ctrl+C must not leave half of it running
            loop.add_signal_handler(sig, tell, "removing the containers, one moment")
        await env.stop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
    return doc


async def _hold(env: Env):
    """--keep: the app needs this program for its database, its mail and Stripe, so it stays until Ctrl+C."""
    db = env.cfg.database
    print(f"\nEverything stays up until you press Ctrl+C.\n  app:      http://{env.web_ips[0]}:{env.cfg.app['port']}\n"
          f"  database: host {env.db_ip}, port {db['port']}, user {db['user']}, name {db['name']}\n"
          f"  logs:     docker compose -p {env.run_id} logs", flush=True)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()


def outcome(doc: dict[str, Any]) -> str:
    """"nothing": the run stopped before the first case. "fault": a fault nobody has accepted. "incomplete": a case could
    not run, for a reason nobody chose. "clean": none of these."""
    if doc.get("stopped") or not doc["cases"]:
        return "nothing"
    accepted = doc.get("accepted") or {}
    if any(c["verdict"] == "bug" and c["id"] not in accepted for c in doc["cases"]):
        return "fault"
    if any(c.get("could_not_run") for c in doc["cases"]):
        return "incomplete"
    return "clean"


def summary(doc: dict[str, Any]) -> dict[str, int]:
    out = {v.value: 0 for v in Verdict}
    for c in doc["cases"]:
        out[c["verdict"]] += 1
    return out


def _write(out_dir: Path, doc: dict[str, Any]):
    (out_dir / "results.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False))
