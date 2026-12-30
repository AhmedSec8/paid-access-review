"""Customers, deliveries and checks during one run."""

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import psycopg
from yarl import URL

from .config import Config, fill
from .env import Env
from .judge import Actual, Judgement, Verdict, expect, judge
from .reasons import say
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
    could_not_run: bool = False  # for a reason nobody chose, unlike a setting that is left out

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
                "points_bug": self.points_bug, "could_not_run": self.could_not_run,
                "control": self.control.to_json() if self.control else None,
                "checks": [c.to_json() for c in self.checks], "evidence": self.evidence,
                "notes": self.notes}


class Session:
    def __init__(self, env: Env):
        self.env, self.cfg, self.world = env, env.cfg, env.world
        self.sender = Sender(urls=[], secret=env.webhook_secret, ready_urls=[])
        self._refresh_urls()
        self.has_subscription = bool(self.cfg.access.get("subscription"))

    def _refresh_urls(self):
        bases = [f"http://{ip}:{self.cfg.app['port']}" for ip in self.env.web_ips]
        self.sender.urls = [b + self.cfg.app["webhook"] for b in bases]
        self.sender.ready_urls = [b + self.cfg.app["ready"] for b in bases]

    async def restart_app(self):
        await self.env.start_app()
        self._refresh_urls()

    # ---------------------------------------------------------- customers
    def new_customer(self, tag: str, create: str | None = None) -> Cust:
        email = f"{tag.lower()}-{secrets.token_hex(3)}@customers.example"
        c = self.world.add_customer(email)
        params = {"id": str(uuid.uuid4()), "customer": email, "stripe_customer": c.id}
        self.env.sql(create or self.cfg.customers["create"], **params)
        # Values the app expects in checkout/subscription metadata or in client_reference_id, e.g. a
        # signed account reference. Each is an SQL query (first column of the first row) or
        # {exec: <command>} run inside the app container (stdout, stripped).
        for key, spec in (self.cfg.customers.get("metadata") or {}).items():
            c.metadata[key] = self._value(f"metadata.{key}", spec, params)
        if spec := self.cfg.customers.get("client_reference_id"):
            c.client_reference_id = self._value("client_reference_id", spec, params)
        actual = self.read(email)
        if actual is None or actual.credits is None:
            raise RuntimeError(say("no_row"))
        return Cust(email=email, stripe_id=c.id, baseline_credits=actual.credits)

    def _value(self, key: str, spec, params: dict) -> str:
        if isinstance(spec, dict) and "exec" in spec:
            import shlex
            import subprocess
            cmd = fill(spec["exec"], {k: shlex.quote(v) for k, v in params.items()})
            cid = subprocess.run(self.env._compose("ps", "-q", self.cfg.app["service"]), check=True,
                                 capture_output=True, text=True, env=self.env.compose_env).stdout.split()[0]
            out = subprocess.run(["docker", "exec", cid, "sh", "-c", cmd], capture_output=True, text=True,
                                 timeout=120)
            if out.returncode != 0 or not out.stdout.strip():
                raise RuntimeError(f"customers.{key}: command failed: {out.stderr[-500:]}")
            return out.stdout.strip().splitlines()[-1]
        rows = self.env.sql(spec, **params)
        if not rows:
            raise RuntimeError(f"customers.{key} returned no row")
        return str(next(iter(rows[0].values())))

    def read(self, email: str) -> Actual | None:
        rows = self.env.sql(self.cfg.access["query"], customer=email)
        if not rows:
            return Actual(credits=None, subscribed=None)
        row = rows[0]
        column = self.cfg.access.get("credits")
        credits = row.get(column) if column else 0            # an app that sells none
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
            raise NotConfigured(say("not_set", key="customers.use_credits"))
        self.env.sql(stmt, customer=cust.email, amount=amount)
        purchase.used_credits += amount

    async def check(self, cust: Cust, label: str, **kw) -> Check:
        """Compare what the customer has with what they should have, once the app has done its work.

        An app that answers first and works later, in a worker, is given time: until its database traffic is quiet,
        and while the result is wrong, up to `app.settle_within` seconds."""
        end = time.monotonic() + float(self.cfg.app["settle_within"])
        while True:
            await self.settle(end)
            exp = expect(self.world, cust.stripe_id, cust.baseline_credits, self.cfg.products, self.cfg.policy)
            j = judge(exp, self.read(cust.email), check_subscription=self.has_subscription, **kw)
            if j.verdict != Verdict.BUG or time.monotonic() >= end:
                return Check(label, cust.email, j)
            await asyncio.sleep(0.5)

    async def time_passes(self, *customers: Cust):
        """Hours or days lie between a payment and its refund, and an app with a queue has long done its work by then.
        So what comes next in the story waits until the customer has what they should have, for `app.settle_within` at most."""
        end = time.monotonic() + float(self.cfg.app["settle_within"])
        for cust in customers:
            while time.monotonic() < end:
                exp = expect(self.world, cust.stripe_id, cust.baseline_credits, self.cfg.products, self.cfg.policy)
                if judge(exp, self.read(cust.email), check_subscription=self.has_subscription).verdict != Verdict.BUG:
                    break
                await asyncio.sleep(0.3)

    async def settle(self, end: float | None = None, quiet: float = 3.5):
        """Wait until no copy and no worker of the app has sent a statement of its own for a moment. The moment is longer
        than the pause between two looks into a queue: 2 seconds in pg-boss, 3 in Laravel, unless somebody changes them."""
        within = float(self.cfg.app["settle_within"])
        if not within or not self.env.proxy:
            return
        end = time.monotonic() + within if end is None else end
        seen, since = self.env.proxy.work, time.monotonic()
        while time.monotonic() < end and time.monotonic() - since < quiet:
            await asyncio.sleep(0.1)
            if self.env.proxy.work != seen:
                seen, since = self.env.proxy.work, time.monotonic()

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

    def buy_refundable(self, cust: Cust):
        """The same, returning the payment itself, which can be refunded or disputed later."""
        got, events = self.buy(cust)
        return (got if self.cfg.credit_price() else self.world.first_payment(got)), events

    def credits_price(self) -> tuple[str, int]:
        price = self.cfg.credit_price()
        if not price:
            raise NotConfigured(say("no_credits"))
        return price, int(self.cfg.products[price]["amount"])

    def subscription_price(self, n: int = 0) -> tuple[str, int]:
        prices = self.cfg.subscription_prices()
        if len(prices) <= n:
            raise NotConfigured(say("no_subscriptions"))
        return prices[n], int(self.cfg.products[prices[n]]["amount"])

    async def visit_success_page(self, checkout_session: str) -> tuple[int | None, str]:
        """The customer comes back from Checkout, in a browser without a sign-in. Returns the last status and the way in words."""
        port = int(self.cfg.app["port"])
        own = {self.env.web_ips[0], "localhost", "127.0.0.1", "0.0.0.0", self.cfg.app["service"]}
        path = fill(self.cfg.app["success_path"], {"session_id": checkout_session, "CHECKOUT_SESSION_ID": checkout_session})
        url, way = URL(f"http://{self.env.web_ips[0]}:{port}{path}"), []
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
            for _ in range(5):
                try:
                    async with http.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=60)) as r:
                        await r.read()
                        status, to = r.status, r.headers.get("Location")
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    return None, ", then ".join([*way, f"GET {url.path} -> {type(e).__name__}"])
                way.append(f"GET {url.path} -> {status}")
                if status not in (301, 302, 303, 307, 308) or not to:
                    break
                url = url.join(URL(to))
                if url.host not in own:                       # a page outside the app
                    break
                url = url.with_scheme("http").with_host(self.env.web_ips[0]).with_port(port)
        return status, ", then ".join(way)

    async def control(self, result: CaseResult) -> str | None:
        """A normal paid purchase before the case, to show the environment works. Returns why it did not."""
        c = self.new_customer("control")
        _, events = self.buy(c)
        label = "control: normal purchase"
        try:
            await self.deliver(events)
        except DeliveryFailed as e:
            result.control = self.not_tested(c, label, str(e))
            return str(e)
        result.control = await self.check(c, label)
        j = result.control.judgement
        return None if j.verdict == Verdict.OK else "; ".join(j.reasons)

    async def preflight(self) -> None:
        """Before any case: do the settings fit the app? Raises NothingChecked with the reason and the app's own words."""
        access = self.cfg.access
        try:
            have = self.env.columns(access["query"], customer="nobody@customers.example")
        except psycopg.Error as e:
            raise NothingChecked(say("query", error=_first_line(e))) from None
        wanted = [access.get("credits"), (access.get("subscription") or {}).get("column"), access.get("plan")]
        missing = [c for c in wanted if c and c not in have]
        if missing:
            raise NothingChecked(say("columns", missing=", ".join(missing), have=", ".join(have) or "-"))
        try:
            c = self.new_customer("check")
        except (psycopg.Error, RuntimeError) as e:
            text = _first_line(e)
            raise NothingChecked(text if text == say("no_row") else say("create", error=text)) from None
        except (TypeError, ValueError):
            raise NothingChecked(say("not_a_number", column=access["credits"], value="text")) from None
        bought, events = self.buy_refundable(c)
        for event in events:
            got = await self.sender.deliver(event, max_attempts=3)
            if Sender.ok(got):
                continue
            code = got[-1].status
            path = self.cfg.app["webhook"]
            if code in (301, 302, 303, 307, 308, 404, 405, 410):
                why = say("path", code=code, path=path)
            elif code in (400, 401, 403, 422):
                why = say("signature", code=code)
            elif code is not None:
                why = say("fails", code=code, type=event["type"])
            else:
                why = say("no_answer", type=event["type"], code=got[-1].error)
            raise NothingChecked(why, await self.env.logs(self.cfg.app["service"]))
        j = (await self.check(c, "check")).judgement
        if j.verdict != Verdict.OK:
            words = "\n".join([await self.env.logs(s) for s in self.env.plan.app])
            raise NothingChecked(say("nothing_given", why="; ".join(j.reasons)), words)
        if path := self.cfg.app.get("success_path"):
            status, way = await self.visit_success_page(bought.checkout_session)
            if status is None or status >= 400:
                raise NothingChecked(say("success_page", path=path, way=way), await self.env.logs(self.cfg.app["service"]))


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0]


class NothingChecked(Exception):
    """The settings and the app do not fit, so no case can say anything."""

    def __init__(self, reason: str, log: str = ""):
        super().__init__(reason)
        self.reason, self.log = reason, log


class NotConfigured(Exception):
    pass


class DeliveryFailed(Exception):
    def __init__(self, event: dict, attempts: list[Attempt]):
        self.event, self.attempts = event, attempts
        codes = [a.status or a.error for a in attempts]
        super().__init__(say("no_2xx", type=event["type"], codes=", ".join(str(c) for c in codes)))
