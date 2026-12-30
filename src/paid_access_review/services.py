"""Which services of the compose file take part in a run, in which order, and how
each one is changed so that it can neither reach nor touch anything outside it.

Everything is read from what Docker Compose itself makes of the file (`docker
compose config`), so variables, `extends`, `include` and several files behave as
they do for the owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import Config, ConfigError


@dataclass
class Plan:
    """before_app holds what the app needs, each after what it needs itself; the database comes first."""

    database: str
    before_app: list[tuple[str, str]] = field(default_factory=list)   # (service, "started" | "healthy" | "completed")
    app: list[str] = field(default_factory=list)                      # the service that takes webhooks, then its workers
    left_out: list[str] = field(default_factory=list)

    @property
    def run_app_code(self) -> list[str]:
        """These get the test database, the test keys and the test certificate: the app, its workers and jobs that
        have to finish first, such as a migration."""
        return self.app + [s for s, how in self.before_app if how == "completed"]

    @property
    def all(self) -> list[str]:
        return [self.database] + [s for s, _ in self.before_app] + self.app


HOW = {"service_started": "started", "service_healthy": "healthy", "service_completed_successfully": "completed"}
_STRENGTH = ("started", "healthy", "completed")


def make_plan(compose: dict[str, Any], cfg: Config) -> Plan:
    services = compose.get("services") or {}
    app = [cfg.app["service"], *cfg.app["workers"]]
    for name in app + [cfg.database["service"]]:
        if name not in services:
            raise ConfigError(f"service `{name}` is not in {cfg.compose_file}; it has: {', '.join(sorted(services))}")
    if len(set(app)) < len(app) or cfg.database["service"] in app:
        raise ConfigError("app.service, app.workers and database.service must be different services")
    plan = Plan(database=cfg.database["service"], app=app)
    order: list[str] = []
    how: dict[str, str] = {}

    def visit(name: str, asked: str):
        if name in app or name == plan.database:
            return
        how[name] = max(how.get(name, "started"), asked, key=_STRENGTH.index)
        if name in order:
            return
        for dep, d in _needs(services[name]).items():
            visit(dep, d)
        order.append(name)

    for name in [plan.database, *app]:
        for dep, d in _needs(services[name]).items():
            visit(dep, d)
    plan.before_app = [(name, how[name]) for name in order]
    plan.left_out = sorted(set(services) - set(plan.all))
    return plan


def _needs(service: dict[str, Any]) -> dict[str, str]:
    return {name: HOW.get(d.get("condition", ""), "started") for name, d in (service.get("depends_on") or {}).items()
            if d.get("required", True)}


def override(compose: dict[str, Any], plan: Plan, network: str, app_env: dict[str, str], app_volumes: list[str]) -> dict[str, Any]:
    """The file laid over the owner's own: one closed network, no ports, no fixed names, no data that existed before."""
    services = compose.get("services") or {}
    out: dict[str, Any] = {}
    for name in plan.all:
        s = services[name]
        aliases = sorted({a for n in (s.get("networks") or {}).values() if n for a in n.get("aliases") or []})
        o: dict[str, Any] = {"networks": Tag("!override", {"par": {"aliases": aliases} if aliases else None}),
                             "ports": Tag("!reset", []), "restart": "no"}
        for key, empty in (("container_name", None), ("depends_on", []), ("links", []), ("network_mode", None), ("profiles", [])):
            if s.get(key):
                o[key] = Tag("!reset", empty)
        volumes: list[Any] = [{"type": "volume", "target": v["target"]} for v in s.get("volumes") or [] if _holds_data(name, v, compose, plan)]
        if name in plan.run_app_code:
            o["environment"] = app_env
            volumes += app_volumes
        if volumes:
            o["volumes"] = volumes
        out[name] = o
    return {"networks": {"par": {"external": True, "name": network}}, "services": out}


def _holds_data(service: str, volume: dict[str, Any], compose: dict[str, Any], plan: Plan) -> bool:
    """True for a mount that would show the run data from before it. Two databases on one folder can also damage it.

    For the database that is every mount but its start scripts, single files and read-only ones. For what else the app
    needs, a volume from outside this compose project, or a folder of this machine where data usually lives."""
    named = (compose.get("volumes") or {}).get(volume.get("source") or "") or {}
    if volume.get("type") == "volume" and named.get("external"):
        return True
    if service in plan.run_app_code or volume.get("type") not in ("bind", "volume"):
        return False
    target = str(volume.get("target", ""))
    if service == plan.database:
        return not (target.startswith("/docker-entrypoint") or volume.get("read_only")
                    or (volume.get("type") == "bind" and Path(volume.get("source") or "/").is_file()))
    return volume.get("type") == "bind" and bool(re.match(r"/data(/|$)|/var/lib/|/bitnami/", target))


class Tag:
    def __init__(self, tag: str, value: Any):
        self.tag, self.value = tag, value


class _Dumper(yaml.SafeDumper):
    pass


def _tag(dumper: yaml.SafeDumper, data: Tag):
    if isinstance(data.value, list):
        return dumper.represent_sequence(data.tag, data.value)
    if isinstance(data.value, dict):
        return dumper.represent_mapping(data.tag, data.value)
    return dumper.represent_scalar(data.tag, "null")


_Dumper.add_representer(Tag, _tag)


def dump(data: dict[str, Any]) -> str:
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False)
