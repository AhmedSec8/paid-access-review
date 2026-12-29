"""Runs a set of cases in one environment and writes results.json."""

from __future__ import annotations

import datetime as dt
import json
import platform
import traceback
from pathlib import Path
from typing import Any

from . import __version__
from .cases import CASES
from .config import Config, ConfigError, safety_scan
from .env import Env
from .judge import Verdict
from .session import CaseResult, DeliveryFailed, NotConfigured, Session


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
                    keep: bool = False) -> dict[str, Any]:
    safety_scan(cfg)
    cases = select(ids)
    out_dir.mkdir(parents=True, exist_ok=True)
    env = Env(cfg, out_dir / "work", compose_env=compose_env)
    started = dt.datetime.now(dt.timezone.utc)
    results: list[CaseResult] = []
    doc: dict[str, Any] = {
        "tool": "paid-access-review", "version": __version__, "config": cfg.name, "label": label,
        "started": started.isoformat(timespec="seconds"), "host": platform.platform(),
        "policy": cfg.policy, "cases": [], "environment": [],
    }
    try:
        await env.start()
        session = Session(env)
        for case in cases:
            r = CaseResult(case.id, case.group, case.title_en, case.title_ar)
            try:
                if not await session.control(r):
                    r.notes.append("the control purchase before this case failed, so the case was not run")
                else:
                    await case.fn(session, r)
            except NotConfigured as e:
                r.checks.append(session.not_tested(None, case.id, str(e)))
            except DeliveryFailed as e:
                r.checks.append(session.not_tested(None, case.id, str(e)))
            except Exception as e:  # report, never hide
                r.checks.append(session.not_tested(None, case.id, f"tool error: {e!r}"))
                r.notes.append(traceback.format_exc()[-1500:])
            results.append(r.finish())
            doc["cases"] = [x.to_json() for x in results]
            _write(out_dir, doc)
    finally:
        doc["environment"] = env.log
        doc["background_statements"] = sorted(env.background)
        doc["stripe_api_requests"] = len(env.stub.requests) if env.stub else 0
        doc["emails_sent"] = len(env.smtp.messages) if env.smtp else 0
        doc["finished"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        _write(out_dir, doc)
        await env.stop(keep=keep)
    return doc


def summary(doc: dict[str, Any]) -> dict[str, int]:
    out = {v.value: 0 for v in Verdict}
    for c in doc["cases"]:
        out[c["verdict"]] += 1
    return out


def _write(out_dir: Path, doc: dict[str, Any]):
    (out_dir / "results.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False))
