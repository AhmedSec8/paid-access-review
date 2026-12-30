"""Signing and delivering webhook events the way Stripe does.

Signature: header ``Stripe-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "t.payload")>``,
as documented at https://docs.stripe.com/webhooks#verify-manually.
Stripe redelivers until it receives a 2xx; `deliver` does the same, waiting
for the app to answer its readiness path between attempts (a signal, not a
fixed number of seconds).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


@dataclass
class Attempt:
    event_id: str
    event_type: str
    status: int | None
    error: str | None = None


@dataclass
class Sender:
    """One URL for each running copy of the app. Every delivery goes to the next copy, as behind a load balancer."""
    urls: list[str]
    secret: str
    ready_urls: list[str]
    _next: int = 0
    attempts: list[Attempt] = field(default_factory=list)

    async def post(self, event: dict[str, Any], *, secret: str | None = None, signature: str | None = None,
                   start: asyncio.Event | None = None, timeout: float = 30.0) -> Attempt:
        payload = json.dumps(event, separators=(",", ":")).encode()
        sig = signature if signature is not None else sign(payload, secret or self.secret)
        headers = {"Content-Type": "application/json; charset=utf-8", "Stripe-Signature": sig,
                   "User-Agent": "Stripe/1.0 (+https://stripe.com/docs/webhooks)"}
        if start is not None:
            await start.wait()
        url = self.urls[self._next % len(self.urls)]
        self._next += 1
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(url, data=payload, headers=headers,
                                  timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                    await r.read()
                    a = Attempt(event["id"], event["type"], r.status)
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as e:
            a = Attempt(event["id"], event["type"], None, type(e).__name__)
        self.attempts.append(a)
        return a

    async def ready(self, attempts: int = 240) -> bool:
        """Every copy answers below 500 again."""
        async with aiohttp.ClientSession() as s:
            for url in self.ready_urls:
                for _ in range(attempts):
                    try:
                        async with s.get(url, timeout=aiohttp.ClientTimeout(total=2), allow_redirects=False) as r:
                            if r.status < 500:
                                break
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
                    await asyncio.sleep(0.5)
                else:
                    return False
        return True

    async def deliver(self, event: dict[str, Any], max_attempts: int = 8) -> list[Attempt]:
        """Send until 2xx, like Stripe. Returns every attempt."""
        out = []
        for _ in range(max_attempts):
            a = await self.post(event)
            out.append(a)
            if a.status is not None and 200 <= a.status < 300:
                return out
            await self.ready()
        return out

    @staticmethod
    def ok(attempts: list[Attempt]) -> bool:
        return bool(attempts) and attempts[-1].status is not None and 200 <= attempts[-1].status < 300
