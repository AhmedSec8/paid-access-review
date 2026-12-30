"""A small model of what Stripe knows about each customer.

The model has two jobs:

1. Produce webhook events that look like Stripe's (same types, same object
   shapes for the fields apps read, API version 2025-04-30.basil).
2. Answer API reads from the local Stripe stand-in (`stub.py`) with state that
   agrees with those events.

It is also the source of truth for what each customer *should* have, because
what a customer should have follows from money, never from the app.

The shapes follow Stripe's API reference. They are a model, not a copy of
Stripe: fields no app in our tests reads are left out. See docs/decisions.md.
"""

from __future__ import annotations

import itertools
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

API_VERSION = "2025-04-30.basil"
DAY = 86400


def _id(prefix: str) -> str:
    return f"{prefix}_par{secrets.token_hex(10)}"


@dataclass
class Purchase:
    """A one-time purchase (credits)."""

    id: str
    customer: str
    price: str
    amount: int
    currency: str
    invoice: str
    payment_intent: str
    charge: str
    checkout_session: str
    method: str = "card"  # card | sepa_debit
    state: str = "open"  # open | pending | paid | failed | expired
    amount_paid: int = 0
    amount_refunded: int = 0
    dispute: str | None = None  # None | needs_response | lost | won
    paid_at: int | None = None
    used_credits: int = 0
    subscription: str | None = None  # set for the first payment of a subscription


@dataclass
class Subscription:
    id: str
    customer: str
    price: str
    status: str = "incomplete"
    cancel_at_period_end: bool = False
    current_period_start: int = 0
    current_period_end: int = 0
    created: int = 0
    metadata: dict[str, str] = field(default_factory=dict)
    ended_early: bool = False  # canceled before the paid period ran out


@dataclass
class Customer:
    id: str
    email: str
    metadata: dict[str, str] = field(default_factory=dict)  # copied onto checkout and subscriptions
    client_reference_id: str | None = None                  # what the app hands to Checkout to know its customer again


@dataclass
class World:
    """Everything the stand-in Stripe knows."""

    clock: int = field(default_factory=lambda: int(time.time()))
    customers: dict[str, Customer] = field(default_factory=dict)
    purchases: dict[str, Purchase] = field(default_factory=dict)
    subscriptions: dict[str, Subscription] = field(default_factory=dict)
    invoices: dict[str, dict[str, Any]] = field(default_factory=dict)
    prices: dict[str, int] = field(default_factory=dict)
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)  # checkout sessions of subscriptions
    session_prices: dict[str, str] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    _seq: itertools.count = field(default_factory=itertools.count)

    # ------------------------------------------------------------------ util
    def tick(self, seconds: int = 1) -> int:
        self.clock += seconds
        return self.clock

    def _event(self, type_: str, obj: dict[str, Any], previous: dict | None = None) -> dict:
        data: dict[str, Any] = {"object": obj}
        if previous is not None:
            data["previous_attributes"] = previous
        evt = {
            "id": _id("evt"),
            "object": "event",
            "api_version": API_VERSION,
            "created": self.tick(),
            "data": data,
            "livemode": False,
            "pending_webhooks": 1,
            "request": {"id": None, "idempotency_key": None},
            "type": type_,
        }
        self.events.append(evt)
        return evt

    def add_customer(self, email: str, metadata: dict[str, str] | None = None) -> Customer:
        cus = Customer(id=_id("cus"), email=email, metadata=dict(metadata or {}))
        self.customers[cus.id] = cus
        return cus

    # --------------------------------------------------------- object shapes
    def invoice_obj(self, inv_id: str) -> dict[str, Any]:
        return self.invoices[inv_id]

    def _new_invoice(self, customer: str, price: str, amount: int, currency: str,
                     subscription: str | None = None, billing_reason: str = "manual") -> dict:
        inv_id = _id("in")
        line = {
            "id": _id("il"),
            "object": "line_item",
            "amount": amount,
            "currency": currency,
            "quantity": 1,
            "pricing": {"type": "price_details",
                        "price_details": {"price": price, "product": f"prod_{price}"},
                        "unit_amount_decimal": str(amount)},
            "period": {"start": self.clock, "end": self.clock},
            "parent": ({"type": "subscription_item_details",
                        "subscription_item_details": {"subscription": subscription}}
                       if subscription else None),
        }
        inv = {
            "id": inv_id,
            "object": "invoice",
            "customer": customer,
            "currency": currency,
            "amount_due": amount,
            "amount_paid": 0,
            "amount_remaining": amount,
            "billing_reason": billing_reason,
            "status": "open",
            "status_transitions": {"finalized_at": self.clock, "paid_at": None,
                                   "marked_uncollectible_at": None, "voided_at": None},
            "lines": {"object": "list", "data": [line], "has_more": False, "total_count": 1,
                      "url": f"/v1/invoices/{inv_id}/lines"},
            "parent": ({"type": "subscription_details",
                        "subscription_details": {"subscription": subscription}}
                       if subscription else None),
            "livemode": False,
            "created": self.clock,
        }
        self.invoices[inv_id] = inv
        return inv

    def checkout_obj(self, p: Purchase, mode: str = "payment", subscription: str | None = None) -> dict:
        payment_status = {"paid": "paid", "pending": "unpaid", "open": "unpaid",
                          "failed": "unpaid", "expired": "unpaid"}[p.state]
        status = "expired" if p.state == "expired" else ("complete" if p.state != "open" else "open")
        return {
            "id": p.checkout_session,
            "object": "checkout.session",
            "mode": mode,
            "customer": p.customer,
            "customer_email": self.customers[p.customer].email,
            "amount_total": p.amount,
            "currency": p.currency,
            "invoice": p.invoice,
            "payment_intent": p.payment_intent if mode == "payment" else None,
            "subscription": subscription,
            "payment_status": payment_status,
            "status": status,
            "payment_method_types": [p.method],
            "metadata": dict(self.customers[p.customer].metadata),
            "client_reference_id": self.customers[p.customer].client_reference_id,
            "livemode": False,
            "created": self.clock,
        }

    def payment_intent_obj(self, p: Purchase) -> dict:
        status = {"paid": "succeeded", "pending": "processing", "open": "requires_payment_method",
                  "failed": "requires_payment_method", "expired": "canceled"}[p.state]
        return {
            "id": p.payment_intent,
            "object": "payment_intent",
            "amount": p.amount,
            "amount_received": p.amount_paid,
            "currency": p.currency,
            "customer": p.customer,
            "latest_charge": p.charge,
            "payment_method_types": [p.method],
            "status": status,
            "livemode": False,
            "created": self.clock,
        }

    def charge_obj(self, p: Purchase) -> dict:
        return {
            "id": p.charge,
            "object": "charge",
            "amount": p.amount,
            "amount_captured": p.amount_paid,
            "amount_refunded": p.amount_refunded,
            "refunded": p.amount_refunded >= p.amount and p.amount > 0,
            "currency": p.currency,
            "customer": p.customer,
            "payment_intent": p.payment_intent,
            "paid": p.state == "paid",
            "status": {"paid": "succeeded", "pending": "pending", "failed": "failed"}.get(p.state, "pending"),
            "disputed": p.dispute is not None,
            "livemode": False,
            "created": self.clock,
        }

    def subscription_obj(self, s: Subscription) -> dict:
        return {
            "id": s.id,
            "object": "subscription",
            "customer": s.customer,
            "status": s.status,
            "cancel_at_period_end": s.cancel_at_period_end,
            "canceled_at": self.clock if s.status == "canceled" else None,
            "created": s.created,
            "metadata": dict(s.metadata),
            "latest_invoice": next((i for i, x in reversed(self.invoices.items())
                                    if ((x.get("parent") or {}).get("subscription_details") or {}).get("subscription") == s.id), None),
            "items": {"object": "list", "has_more": False, "total_count": 1,
                      "url": f"/v1/subscription_items?subscription={s.id}",
                      "data": [{
                          "id": f"si_{s.id[4:]}",
                          "object": "subscription_item",
                          "price": {"id": s.price, "object": "price", "product": f"prod_{s.price}",
                                    "unit_amount": self.prices.get(s.price, 0),
                                    "recurring": {"interval": "month", "interval_count": 1}},
                          "plan": {"id": s.price, "object": "plan", "active": True, "product": f"prod_{s.price}",
                                   "amount": self.prices.get(s.price, 0), "currency": "eur",
                                   "interval": "month", "interval_count": 1},
                          "quantity": 1,
                          "current_period_start": s.current_period_start,
                          "current_period_end": s.current_period_end,
                          "subscription": s.id,
                      }]},
            "livemode": False,
        }

    # -------------------------------------------------------------- one-time
    def start_purchase(self, customer: str, price: str, amount: int, currency: str = "eur",
                       method: str = "card") -> Purchase:
        self.prices[price] = amount
        inv = self._new_invoice(customer, price, amount, currency)
        p = Purchase(id=_id("pur"), customer=customer, price=price, amount=amount, currency=currency,
                     invoice=inv["id"], payment_intent=_id("pi"), charge=_id("ch"),
                     checkout_session=_id("cs"), method=method)
        self.purchases[p.id] = p
        return p

    def _mark_invoice_paid(self, p: Purchase) -> dict:
        inv = self.invoices[p.invoice]
        inv["status"] = "paid"
        inv["amount_paid"] = p.amount
        inv["amount_remaining"] = 0
        inv["status_transitions"]["paid_at"] = self.clock
        return inv

    def pay_card(self, p: Purchase) -> list[dict]:
        """Checkout with a card: money is taken at once."""
        p.state, p.amount_paid, p.paid_at = "paid", p.amount, self.tick()
        inv = self._mark_invoice_paid(p)
        return [
            self._event("checkout.session.completed", self.checkout_obj(p)),
            self._event("charge.succeeded", self.charge_obj(p)),
            self._event("payment_intent.succeeded", self.payment_intent_obj(p)),
            self._event("invoice.paid", dict(inv)),
            self._event("invoice.payment_succeeded", dict(inv)),
        ]

    def abandon(self, p: Purchase) -> list[dict]:
        """The customer opened checkout and never paid."""
        p.state = "expired"
        self.invoices[p.invoice]["status"] = "void"
        return [self._event("checkout.session.expired", self.checkout_obj(p))]

    def pay_partially(self, p: Purchase, amount_paid: int) -> list[dict]:
        """Part of the amount arrived (e.g. a bank transfer that fell short)."""
        p.state = "open"
        p.amount_paid = amount_paid
        inv = self.invoices[p.invoice]
        inv["amount_paid"] = amount_paid
        inv["amount_remaining"] = p.amount - amount_paid
        pi = self.payment_intent_obj(p)
        pi["status"] = "requires_action"
        pi["next_action"] = {"type": "display_bank_transfer_instructions",
                             "display_bank_transfer_instructions": {
                                 "amount_remaining": p.amount - amount_paid}}
        return [
            self._event("payment_intent.partially_funded", pi),
            self._event("invoice.updated", dict(inv), previous={"amount_paid": 0}),
        ]

    def pay_sepa_start(self, p: Purchase) -> list[dict]:
        """A bank debit was submitted. The money is not there yet."""
        p.method, p.state = "sepa_debit", "pending"
        return [
            self._event("checkout.session.completed", self.checkout_obj(p)),
            self._event("payment_intent.processing", self.payment_intent_obj(p)),
        ]

    def pay_sepa_succeed(self, p: Purchase, days: int = 4) -> list[dict]:
        self.tick(days * DAY)
        p.state, p.amount_paid, p.paid_at = "paid", p.amount, self.clock
        inv = self._mark_invoice_paid(p)
        return [
            self._event("checkout.session.async_payment_succeeded", self.checkout_obj(p)),
            self._event("charge.succeeded", self.charge_obj(p)),
            self._event("payment_intent.succeeded", self.payment_intent_obj(p)),
            self._event("invoice.paid", dict(inv)),
            self._event("invoice.payment_succeeded", dict(inv)),
        ]

    def pay_sepa_fail(self, p: Purchase, days: int = 4) -> list[dict]:
        self.tick(days * DAY)
        p.state = "failed"
        inv = self.invoices[p.invoice]
        return [
            self._event("checkout.session.async_payment_failed", self.checkout_obj(p)),
            self._event("charge.failed", self.charge_obj(p)),
            self._event("payment_intent.payment_failed", self.payment_intent_obj(p)),
            self._event("invoice.payment_failed", dict(inv)),
        ]

    def refund(self, p: Purchase, amount: int | None = None) -> list[dict]:
        amount = p.amount - p.amount_refunded if amount is None else amount
        p.amount_refunded += amount
        refund = {"id": _id("re"), "object": "refund", "amount": amount, "charge": p.charge,
                  "payment_intent": p.payment_intent, "currency": p.currency, "status": "succeeded",
                  "created": self.tick()}
        return [
            self._event("charge.refunded", self.charge_obj(p),
                        previous={"amount_refunded": p.amount_refunded - amount}),
            self._event("refund.created", refund),
        ]

    def dispute_open(self, p: Purchase) -> list[dict]:
        p.dispute = "needs_response"
        d = self._dispute_obj(p)
        return [self._event("charge.dispute.created", d),
                self._event("charge.dispute.funds_withdrawn", d)]

    def dispute_close(self, p: Purchase, won: bool) -> list[dict]:
        p.dispute = "won" if won else "lost"
        d = self._dispute_obj(p)
        evts = [self._event("charge.dispute.closed", d)]
        if won:
            evts.append(self._event("charge.dispute.funds_reinstated", d))
        return evts

    def _dispute_obj(self, p: Purchase) -> dict:
        return {"id": f"dp_{p.charge[3:]}", "object": "dispute", "amount": p.amount,
                "charge": p.charge, "payment_intent": p.payment_intent, "currency": p.currency,
                "status": p.dispute, "reason": "fraudulent", "created": self.tick()}

    # ---------------------------------------------------------- subscriptions
    def open_checkout(self, customer: str, price: str, amount: int, currency: str = "eur") -> dict[str, Any]:
        """The checkout session of a subscription, opened and not paid yet."""
        self.prices[price] = amount
        cus = self.customers[customer]
        cs = {"id": _id("cs"), "object": "checkout.session", "mode": "subscription", "customer": customer,
              "customer_email": cus.email, "subscription": None, "invoice": None, "payment_intent": None,
              "payment_status": "unpaid", "status": "open", "amount_total": amount, "currency": currency,
              "metadata": dict(cus.metadata), "client_reference_id": cus.client_reference_id,
              "livemode": False, "created": self.clock}
        self.sessions[cs["id"]], self.session_prices[cs["id"]] = cs, price
        return cs

    def subscribe(self, customer: str, price: str, amount: int, currency: str = "eur") -> tuple[Subscription, list[dict]]:
        self.prices[price] = amount
        now = self.tick()
        real = self.real_now()
        s = Subscription(id=_id("sub"), customer=customer, price=price, status="active",
                         current_period_start=real, current_period_end=real + 30 * DAY, created=now,
                         metadata=dict(self.customers[customer].metadata))
        self.subscriptions[s.id] = s
        inv = self._new_invoice(customer, price, amount, currency, subscription=s.id,
                                billing_reason="subscription_create")
        inv.update(status="paid", amount_paid=amount, amount_remaining=0)
        inv["status_transitions"]["paid_at"] = now
        cs = self.open_checkout(customer, price, amount, currency)
        cs.update(subscription=s.id, invoice=inv["id"], payment_status="paid", status="complete")
        pay = Purchase(id=_id("pur"), customer=customer, price=price, amount=amount, currency=currency, invoice=inv["id"],
                       payment_intent=_id("pi"), charge=_id("ch"), checkout_session=cs["id"], state="paid", amount_paid=amount,
                       paid_at=now, subscription=s.id)
        self.purchases[pay.id] = pay
        created = self.subscription_obj(s)
        created["status"] = "incomplete"
        return s, [
            self._event("customer.subscription.created", created),
            self._event("checkout.session.completed", cs),
            self._event("invoice.paid", dict(inv)),
            self._event("invoice.payment_succeeded", dict(inv)),
            self._event("customer.subscription.updated", self.subscription_obj(s),
                        previous={"status": "incomplete"}),
        ]

    def first_payment(self, s: Subscription) -> Purchase:
        return next(p for p in self.purchases.values() if p.subscription == s.id)

    def never_paid(self, customer: str, price: str, amount: int, currency: str = "eur") -> list[dict]:
        """The first payment of a subscription fails, and Stripe gives up on it."""
        self.prices[price] = amount
        real = self.real_now()
        s = Subscription(id=_id("sub"), customer=customer, price=price, status="incomplete", current_period_start=real,
                         current_period_end=real + 30 * DAY, created=self.tick(), metadata=dict(self.customers[customer].metadata))
        self.subscriptions[s.id] = s
        inv = self._new_invoice(customer, price, amount, currency, subscription=s.id, billing_reason="subscription_create")
        out = [self._event("customer.subscription.created", self.subscription_obj(s)),
               self._event("invoice.payment_failed", dict(inv))]
        s.status, inv["status"] = "incomplete_expired", "void"
        return out + [self._event("customer.subscription.updated", self.subscription_obj(s), previous={"status": "incomplete"})]

    def cancel_at_period_end(self, s: Subscription) -> list[dict]:
        s.cancel_at_period_end = True
        return [self._event("customer.subscription.updated", self.subscription_obj(s),
                            previous={"cancel_at_period_end": False})]

    @staticmethod
    def real_now() -> int:
        """Wall-clock time. Apps compare period ends with their own clock, which
        we cannot move, so a period that has "ended" must end in the real past."""
        return int(time.time())

    def period_ends(self, s: Subscription) -> list[dict]:
        """The paid period ran out on a subscription set to cancel."""
        s.current_period_end = min(s.current_period_end, self.real_now() - 60)
        self.tick()
        s.status = "canceled"
        return [self._event("customer.subscription.deleted", self.subscription_obj(s))]

    def cancel_now(self, s: Subscription) -> list[dict]:
        """Canceled at once. Stripe keeps current_period_end at the end of the
        period already paid for; whether access lasts until then is the owner's call."""
        s.status = "canceled"
        s.ended_early = s.current_period_end > self.real_now()
        return [self._event("customer.subscription.deleted", self.subscription_obj(s))]

    def renewal(self, s: Subscription, succeeds: bool) -> list[dict]:
        s.current_period_end = min(s.current_period_end, self.real_now() - 60)  # the period ran out
        self.tick(DAY)
        amount = self.prices.get(s.price, 0)
        inv = self._new_invoice(s.customer, s.price, amount, "eur", subscription=s.id,
                                billing_reason="subscription_cycle")
        if succeeds:
            prev_status = s.status
            s.status = "active"
            s.current_period_start = s.current_period_end
            s.current_period_end = self.real_now() + 30 * DAY
            inv.update(status="paid", amount_paid=amount, amount_remaining=0)
            inv["status_transitions"]["paid_at"] = self.clock
            evts = [self._event("invoice.paid", dict(inv)),
                    self._event("invoice.payment_succeeded", dict(inv))]
            evts.append(self._event("customer.subscription.updated", self.subscription_obj(s),
                                    previous={"status": prev_status} if prev_status != "active"
                                    else {"current_period_end": s.current_period_start - 1}))
            return evts
        s.status = "past_due"
        return [self._event("invoice.payment_failed", dict(inv)),
                self._event("customer.subscription.updated", self.subscription_obj(s),
                            previous={"status": "active"})]

    def retry_failed_invoice(self, s: Subscription, succeeds: bool) -> list[dict]:
        """Stripe retries the open renewal invoice; it now succeeds or the subscription ends."""
        open_inv = [i for i in self.invoices.values()
                    if i["customer"] == s.customer and i["status"] == "open"
                    and (i.get("parent") or {}).get("subscription_details", {}).get("subscription") == s.id]
        self.tick(3 * DAY)
        if succeeds:
            inv = open_inv[-1]
            inv.update(status="paid", amount_paid=inv["amount_due"], amount_remaining=0)
            inv["status_transitions"]["paid_at"] = self.clock
            s.status = "active"
            s.current_period_start, s.current_period_end = self.real_now(), self.real_now() + 30 * DAY
            return [self._event("invoice.paid", dict(inv)),
                    self._event("invoice.payment_succeeded", dict(inv)),
                    self._event("customer.subscription.updated", self.subscription_obj(s),
                                previous={"status": "past_due"})]
        s.status = "canceled"
        return [self._event("invoice.payment_failed", dict(open_inv[-1])),
                self._event("customer.subscription.deleted", self.subscription_obj(s))]

    def change_plan(self, s: Subscription, new_price: str, amount: int) -> list[dict]:
        old = s.price
        self.prices[new_price] = amount
        s.price = new_price
        return [self._event("customer.subscription.updated", self.subscription_obj(s),
                            previous={"items": {"data": [{"price": {"id": old}}]}})]

    # ------------------------------------------------- what the app may write
    def update_customer(self, obj_id: str, change: dict[str, Any]) -> dict | None:
        c = self.customers.get(obj_id)
        if c is None:
            return None
        c.email = change.get("email", c.email)
        _merge_metadata(c.metadata, change.get("metadata"))
        return self.find("customers", obj_id)

    def update_subscription(self, obj_id: str, change: dict[str, Any]) -> dict | None:
        """Metadata only. A change of money or time by the app itself is not modelled."""
        s = self.subscriptions.get(obj_id)
        if s is None:
            return None
        _merge_metadata(s.metadata, change.get("metadata"))
        return self.subscription_obj(s)

    # ------------------------------------------------------------------ reads
    def listed(self, kind: str, by: dict[str, Any]) -> list[dict]:
        """GET /v1/<kind> with the filters of stub.LISTS, the newest first."""
        if kind == "subscriptions":
            subs = self.list_subscriptions(by.get("customer"), by.get("status"))
            return [s for s in subs if by.get("price") in (None, s["items"]["data"][0]["price"]["id"])]
        if kind == "invoices":
            out = [i for i in self.invoices.values() if by.get("subscription") in (
                None, ((i.get("parent") or {}).get("subscription_details") or {}).get("subscription"))]
        elif kind == "customers":
            out = [self.find("customers", c) for c, x in self.customers.items() if by.get("email") in (None, x.email)]
        else:
            make = {"charges": self.charge_obj, "payment_intents": self.payment_intent_obj, "checkout/sessions": self.checkout_obj}[kind]
            out = [make(p) for p in self.purchases.values() if (p.subscription is None if kind == "checkout/sessions" else p.state != "open")]
            if kind == "checkout/sessions":
                out += list(self.sessions.values())
        for key in ("customer", "payment_intent", "status", "subscription"):
            if key in by and not (kind == "invoices" and key == "subscription"):
                out = [o for o in out if o.get(key) == by[key]]
        return list(reversed(out))

    def list_subscriptions(self, customer: str | None, status: str | None) -> list[dict]:
        subs = [s for s in self.subscriptions.values() if customer is None or s.customer == customer]
        if status not in (None, "all"):
            subs = [s for s in subs if s.status == status]
        elif status is None:
            subs = [s for s in subs if s.status not in ("canceled", "incomplete_expired")]
        subs.sort(key=lambda s: s.created, reverse=True)
        return [self.subscription_obj(s) for s in subs]

    def find(self, kind: str, obj_id: str) -> dict | None:
        if kind == "subscriptions" and obj_id in self.subscriptions:
            return self.subscription_obj(self.subscriptions[obj_id])
        if kind == "invoices" and obj_id in self.invoices:
            return self.invoices[obj_id]
        if kind == "customers" and obj_id in self.customers:
            c = self.customers[obj_id]
            return {"id": c.id, "object": "customer", "email": c.email, "metadata": dict(c.metadata), "livemode": False}
        if kind == "checkout/sessions" and obj_id in self.sessions:
            return self.sessions[obj_id]
        if kind == "prices" and obj_id in self.prices:
            return {"id": obj_id, "object": "price", "active": True, "currency": "eur", "product": f"prod_{obj_id}",
                    "unit_amount": self.prices[obj_id], "metadata": {}, "livemode": False}
        if kind == "products" and obj_id.removeprefix("prod_") in self.prices:
            return {"id": obj_id, "object": "product", "active": True, "name": obj_id.removeprefix("prod_"), "metadata": {},
                    "default_price": obj_id.removeprefix("prod_"), "livemode": False}
        for p in self.purchases.values():
            if kind == "payment_intents" and p.payment_intent == obj_id:
                return self.payment_intent_obj(p)
            if kind == "charges" and p.charge == obj_id:
                return self.charge_obj(p)
            if kind == "checkout/sessions" and p.checkout_session == obj_id:
                return self.checkout_obj(p)
        return None

    def line_items(self, session_id: str) -> list[dict] | None:
        for p in self.purchases.values():
            if p.checkout_session == session_id and p.subscription is None:
                return [{"id": _id("li"), "object": "item", "amount_total": p.amount,
                         "currency": p.currency, "quantity": 1,
                         "price": {"id": p.price, "object": "price", "product": f"prod_{p.price}", "unit_amount": p.amount}}]
        if session_id in self.sessions:
            s = self.sessions[session_id]
            price = self.session_prices[session_id]
            return [{"id": _id("li"), "object": "item", "amount_total": s["amount_total"], "currency": s["currency"], "quantity": 1,
                     "price": {"id": price, "object": "price", "product": f"prod_{price}", "unit_amount": s["amount_total"],
                               "recurring": {"interval": "month", "interval_count": 1}}}]
        return None


def _merge_metadata(have: dict[str, str], change: dict[str, str] | None) -> None:
    for k, v in (change or {}).items():
        if v == "":
            have.pop(k, None)
        else:
            have[k] = v
