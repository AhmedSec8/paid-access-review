"""Reading the YAML settings file, and the safety checks that run before anything starts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

LIVE_KEY = re.compile(r"\b(sk|rk)_live_[0-9A-Za-z]{4,}")
DEFAULT_CA_ENV = ["NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"]


class ConfigError(Exception):
    pass


class SafetyError(Exception):
    pass


@dataclass
class Config:
    path: Path
    name: str
    app: dict[str, Any]
    stripe: dict[str, Any]
    database: dict[str, Any]
    customers: dict[str, Any]
    access: dict[str, Any]
    products: dict[str, dict[str, Any]]
    policy: dict[str, str] = field(default_factory=dict)
    accepted: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def base(self) -> Path:
        return self.path.parent

    @property
    def compose_file(self) -> Path:
        return (self.base / self.app["compose"]).resolve()

    def credit_price(self) -> str | None:
        for price, p in self.products.items():
            if p.get("credits"):
                return price
        return None

    def subscription_prices(self) -> list[str]:
        return [price for price, p in self.products.items() if p.get("subscription")]


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must hold `key: value` settings")
    return raw


def _need(d: dict, key: str, where: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise ConfigError(f"missing `{where}.{key}`")
    return d[key]


def load(path: str | Path) -> Config:
    path = Path(path).resolve()
    if not path.is_file():
        raise ConfigError(f"settings file not found: {path}")
    raw = _read_yaml(path)
    app = raw.get("app") or {}
    for k in ("compose", "service", "port", "webhook", "ready"):
        _need(app, k, "app")
    app.setdefault("env", {})
    app.setdefault("ca_env", list(DEFAULT_CA_ENV))
    app.setdefault("ca_files", [])
    app["workers"] = app.get("workers") or []
    if not isinstance(app["workers"], list) or not all(isinstance(w, str) for w in app["workers"]):
        raise ConfigError("`app.workers` must be a list of service names")
    app.setdefault("start_within", 120)
    app.setdefault("settle_within", 45 if app["workers"] else 0)
    for k in ("start_within", "settle_within"):
        if not isinstance(app[k], (int, float)) or isinstance(app[k], bool) or app[k] < 0:
            raise ConfigError(f"`app.{k}` must be a number of seconds")
    for k in ("webhook", "ready"):
        if not str(app[k]).startswith("/"):
            raise ConfigError(f"`app.{k}` must be a path that starts with /")
    stripe = raw.get("stripe") or {}
    for k in ("api_key_env", "webhook_secret_env"):
        _need(stripe, k, "stripe")
    db = raw.get("database") or {}
    for k in ("service", "user", "password", "name"):
        _need(db, k, "database")
    if not db.get("url_env") and not any("{db_port}" in str(v) for v in app["env"].values()):
        raise ConfigError("missing `database.url_env`; an app that takes the address in parts can have "
                          "`{db_host}` and `{db_port}` in `app.env` instead")
    db.setdefault("url", "postgresql://{user}:{password}@{host}:{port}/{name}?sslmode=disable")
    db.setdefault("port", 5432)
    customers = raw.get("customers") or {}
    _need(customers, "create", "customers")
    access = raw.get("access") or {}
    _need(access, "query", "access")
    products = raw.get("products") or {}
    if not products:
        raise ConfigError("`products` is empty")
    for price, p in products.items():
        if p.get("credits") and p.get("subscription"):
            raise ConfigError(f"product {price} has `credits` and `subscription`. A subscription that brings credits with every "
                              "payment cannot be checked yet; leave `credits` out to check its access alone")
        if not (p.get("credits") or p.get("subscription")):
            raise ConfigError(f"product {price}: give `credits` or `subscription`")
        p.setdefault("amount", 1000)
    if any(p.get("credits") for p in products.values()):
        _need(access, "credits", "access")
    elif not access.get("subscription"):
        raise ConfigError("missing `access.subscription`: every product is a subscription, and nothing says who has access")
    policy = raw.get("policy") or {}
    from .judge import POLICY_KEYS
    for k, v in policy.items():
        if k not in POLICY_KEYS:
            raise ConfigError(f"unknown policy `{k}`; known: {', '.join(POLICY_KEYS)}")
        if v not in POLICY_KEYS[k] + ("ask",):
            raise ConfigError(f"policy `{k}` must be one of {POLICY_KEYS[k] + ('ask',)}")
    accepted = raw.get("accepted") or {}
    if not isinstance(accepted, dict) or not all(isinstance(v, str) and v.strip() for v in accepted.values()):
        raise ConfigError("`accepted` must give a reason in words for each case, e.g. B6: reconciled with Stripe every night")
    from .cases import CASES
    if unknown := sorted(set(accepted) - {c.id for c in CASES}):
        raise ConfigError(f"unknown case in `accepted`: {', '.join(unknown)}; see `par cases`")
    cfg = Config(path=path, accepted=dict(accepted), name=raw.get("name") or path.stem, app=app, stripe=stripe, database=db,
                 customers=customers, access=access, products=products,
                 policy={k: v for k, v in policy.items() if v != "ask"}, raw=raw)
    if not cfg.compose_file.exists():
        raise ConfigError(f"compose file not found: {cfg.compose_file}")
    return cfg


def safety_scan(cfg: Config, extra_files: list[Path] | None = None) -> None:
    """Refuse to run near live Stripe keys.

    Scans the settings file, the compose file, the `.env` that compose reads
    beside it, and every env_file it names. `refuse_live` then scans what
    Docker Compose makes of all of them, shell variables included.
    """
    files = [cfg.path, cfg.compose_file, cfg.compose_file.parent / ".env"] + list(extra_files or [])
    compose = _read_yaml(cfg.compose_file)
    for svc in (compose.get("services") or {}).values():
        env_files = svc.get("env_file") or []
        if isinstance(env_files, (str, dict)):
            env_files = [env_files]
        for ef in env_files:
            p = ef["path"] if isinstance(ef, dict) else ef
            files.append((cfg.compose_file.parent / p).resolve())
    for f in files:
        if f.exists() and LIVE_KEY.search(f.read_text(errors="replace")):
            raise SafetyError(f"a live Stripe key (sk_live_/rk_live_) appears in {f}. "
                              "paid-access-review only runs with test data.")


def refuse_live(resolved: str) -> None:
    if LIVE_KEY.search(resolved):
        raise SafetyError("a live Stripe key (sk_live_/rk_live_) appears in what Docker Compose makes of the file, "
                          "for example from a variable of this shell. paid-access-review only runs with test data.")


def fill(text: Any, values: dict[str, Any]) -> str:
    """Puts values in place of `{name}`. Every other brace stays, for example the ones of a JSON value."""
    out = str(text).lower() if isinstance(text, bool) else str(text)
    for name, value in values.items():
        out = out.replace("{" + name + "}", str(value))
    return out


def sql_params(sql: str) -> str:
    """`:name` placeholders to psycopg's `%(name)s`, leaving `::casts` alone."""
    sql = sql.replace("%", "%%")
    return re.sub(r"(?<![:\w]):([A-Za-z_]\w*)", r"%(\1)s", sql)
