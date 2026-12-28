"""Customers, deliveries and checks during one run."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .env import Env
from .judge import Actual, Judgement, Verdict, expect, judge
from .sender import Attempt, Sender


@dataclass
class Cust:
    email: str
    stripe_id: str
    baseline_credits: int


@dataclass
class Check:
    label: str
    customer: str
    judgement: Judgement
    info: bool = False  # shown in the report, not counted in the case verdict

    def to_json(self) -> dict[str, Any]:
        j = self.judgement
        return {"label": self.label, "customer": self.customer, "verdict": j.verdict.value,
                "reasons": j.reasons, "expected": j.expected, "actual": j.actual,
                "questions": j.questions, "info": self.info}


@dataclass
class CaseResult:
    id: str
    group: str
    title_en: str
    title_ar: str
    verdict: Verdict = Verdict.NOT_TESTED
    checks: list[Check] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    control: Check | None = None
    points_total: int = 0
    points_bug: int = 0

    def finish(self) -> "CaseResult":
        vs = [c.judgement.verdict for c in self.checks if not c.info]
        if not vs:
            self.verdict = Verdict.NOT_TESTED
        elif Verdict.BUG in vs:
            self.verdict = Verdict.BUG
        elif Verdict.NEEDS_DECISION in vs:
            self.verdict = Verdict.NEEDS_DECISION
        elif all(v == Verdict.OK for v in vs):
            self.verdict = Verdict.OK
        else:
            self.verdict = Verdict.NOT_TESTED
        return self

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "group": self.group, "title_en": self.title_en, "title_ar": self.title_ar,
                "verdict": self.verdict.value, "points_total": self.points_total,
                "points_bug": self.points_bug,
                "control": self.control.to_json() if self.control else None,
                "checks": [c.to_json() for c in self.checks], "evidence": self.evidence,
                "notes": self.notes}


class Session:
    def __init__(self, env: Env):
        self.env, self.cfg, self.world = env, env.cfg, env.world
        port = self.cfg.app["port"]
        self.sender = Sender(url="", secret=env.webhook_secret, ready_url="")
        self._refresh_urls()
        self.has_subscription = bool(self.cfg.access.get("subscription"))

    def _refresh_urls(self):
        base = f"http://{self.env.web_ip}:{self.cfg.app['port']}"
        self.sender.url = base + self.cfg.app["webhook"]
        self.sender.ready_url = base + self.cfg.app["ready"]

    async def restart_app(self):
        await self.env.start_app()
        self._refresh_urls()

    # ---------------------------------------------------------- customers
    def new_customer(self, tag: str) -> Cust:
        email = f"{tag.lower()}-{secrets.token_hex(3)}@customers.example"
        c = self.world.add_customer(email)
        params = {"id": str(uuid.uuid4()), "customer": email, "stripe_customer": c.id}
        self.env.sql(self.cfg.customers["create"], **params)
        # Values the app expects in checkout/subscription metadata, e.g. a signed
        # account reference. Each is an SQL query (first column of the first row)
        # or {exec: <command>} run inside the app container (stdout, stripped).
        for key, spec in (self.cfg.customers.get("metadata") or {}).items():
            c.metadata[key] = self._metadata_value(key, spec, params)
        actual = self.read(email)
        if actual is None or actual.credits is None:
            raise RuntimeError(f"customers.create ran but access.query finds no row for {email}")
        return Cust(email=email, stripe_id=c.id, baseline_credits=actual.credits)

    def _metadata_value(self, key: str, spec, params: dict) -> str:
        if isinstance(spec, dict) and "exec" in spec:
            import shlex
            import subprocess
            cmd = spec["exec"].format(**{k: shlex.quote(v) for k, v in params.items()})
            cid = subprocess.run(self.env._compose("ps", "-q", self.cfg.app["service"]), check=True,
                                 capture_output=True, text=True, env=self.env.compose_env).stdout.strip()
            out = subprocess.run(["docker", "exec", cid, "sh", "-c", cmd], capture_output=True, text=True,
                                 timeout=120)
            if out.returncode != 0 or not out.stdout.strip():
                raise RuntimeError(f"customers.metadata.{key}: command failed: {out.stderr[-500:]}")
            return out.stdout.strip().splitlines()[-1]
        rows = self.env.sql(spec, **params)
        if not rows:
            raise RuntimeError(f"customers.metadata.{key} returned no row")
        return str(next(iter(rows[0].values())))

    def read(self, email: str) -> Actual | None:
        rows = self.env.sql(self.cfg.access["query"], customer=email)
        if not rows:
            return Actual(credits=None, subscribed=None)
        row = rows[0]
        credits = row.get(self.cfg.access["credits"])
        sub_cfg = self.cfg.access.get("subscription")
        subscribed = None
        if sub_cfg:
            subscribed = row.get(sub_cfg["column"]) in set(sub_cfg["active"])
        plan_col = self.cfg.access.get("plan")
        plan = row.get(plan_col) if plan_col else None
        return Actual(credits=int(credits) if credits is not None else None, subscribed=subscribed,
                      plan=plan)

    def use_credits(self, cust: Cust, purchase, amount: int) -> None:
        stmt = self.cfg.customers.get("use_credits")
        if not stmt:
            raise NotConfigured("customers.use_credits is not set")
        self.env.sql(stmt, customer=cust.email, amount=amount)
        purchase.used_credits += amount

    def check(self, cust: Cust, label: str, **kw) -> Check:
        exp = expect(self.world, cust.stripe_id, cust.baseline_credits, self.cfg.products, self.cfg.policy)
        act = self.read(cust.email)
        j = judge(exp, act, check_subscription=self.has_subscription, **kw)
        return Check(label, cust.email, j)

    def not_tested(self, cust: Cust | None, label: str, why: str) -> Check:
        exp = (expect(self.world, cust.stripe_id, cust.baseline_credits, self.cfg.products, self.cfg.policy)
               if cust else None)
        if exp is None:
            from .judge import Expectation
            exp = Expectation(set(), set())
        return Check(label, cust.email if cust else "-", judge(exp, None, ran=False, proof_note=why))

    # ----------------------------------------------------------- delivery
    async def deliver(self, events: list[dict], max_attempts: int = 8) -> list[Attempt]:
        out: list[Attempt] = []
        for e in events:
            got = await self.sender.deliver(e, max_attempts=max_attempts)
            out += got
            if not Sender.ok(got):
                raise DeliveryFailed(e, got)
        return out

    async def post_together(self, event: dict, copies: int = 2) -> list[Attempt]:
        """Send copies of one event at the same instant."""
        go = asyncio.Event()
        tasks = [asyncio.create_task(self.sender.post(event, start=go)) for _ in range(copies)]
        await asyncio.sleep(0)
        go.set()
        return list(await asyncio.gather(*tasks))

    def buy(self, cust: Cust):
        """A normal paid purchase: credits if the app sells them, else a subscription."""
        if self.cfg.credit_price():
            price, amount = self.credits_price()
            p = self.world.start_purchase(cust.stripe_id, price, amount)
            return p, self.world.pay_card(p)
        price, amount = self.subscription_price()
        return self.world.subscribe(cust.stripe_id, price, amount)

    def credits_price(self) -> tuple[str, int]:
        price = self.cfg.credit_price()
        if not price:
            raise NotConfigured("no product with `credits` in products")
        return price, int(self.cfg.products[price]["amount"])

    def subscription_price(self, n: int = 0) -> tuple[str, int]:
        prices = self.cfg.subscription_prices()
        if len(prices) <= n:
            raise NotConfigured("not enough products with `subscription` in products")
        return prices[n], int(self.cfg.products[prices[n]]["amount"])

    async def control(self, result: CaseResult) -> bool:
        """A normal paid purchase before the case, to show the environment works."""
        c = self.new_customer("control")
        _, events = self.buy(c)
        label = "control: normal purchase"
        try:
            await self.deliver(events)
        except DeliveryFailed as e:
            result.control = self.not_tested(c, label, str(e))
            return False
        result.control = self.check(c, label)
        return result.control.judgement.verdict == Verdict.OK


class NotConfigured(Exception):
    pass


class DeliveryFailed(Exception):
    def __init__(self, event: dict, attempts: list[Attempt]):
        self.event, self.attempts = event, attempts
        codes = [a.status or a.error for a in attempts]
        super().__init__(f"{event['type']} {event['id']} never got a 2xx: {codes}")
