"""The test cases, by group (plan section 6).

Every case uses fresh customers, so one customer's result never hides
another's. Every case starts with a control purchase; if the control fails,
the case is reported as not tested.
"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from .judge import Verdict
from .pgproxy import Step
from .sender import Sender
from .session import CaseResult, DeliveryFailed, NotConfigured, Session
from .world import World


@dataclass
class Case:
    id: str
    group: str
    title_en: str
    title_ar: str
    fn: Callable[[Session, CaseResult], Awaitable[None]]


CASES: list[Case] = []


def case(id: str, title_en: str, title_ar: str):
    def deco(fn):
        CASES.append(Case(id, id[0], title_en, title_ar, fn))
        return fn
    return deco


def ev_summary(events: list[dict]) -> str:
    return ", ".join(e["type"] for e in events)


# ------------------------------------------------------------------ group A
@case("A1", "Paid, got it", "دفع فأخذ")
async def a1(s: Session, r: CaseResult):
    c = s.new_customer("a1")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_card(p)
    await s.deliver(evts)
    r.evidence.append(f"delivered: {ev_summary(evts)}")
    r.checks.append(s.check(c, "after payment"))


@case("A2", "Did not pay, got nothing", "لم يدفع فلم يأخذ")
async def a2(s: Session, r: CaseResult):
    c = s.new_customer("a2")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.abandon(p)
    await s.deliver(evts)
    r.evidence.append(f"delivered: {ev_summary(evts)}")
    r.checks.append(s.check(c, "checkout abandoned"))


@case("A3", "Paid only part", "دفع جزءًا فقط")
async def a3(s: Session, r: CaseResult):
    c = s.new_customer("a3")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_partially(p, amount // 2)
    await s.deliver(evts)
    r.evidence.append(f"delivered: {ev_summary(evts)} (paid {amount // 2} of {amount})")
    r.checks.append(s.check(c, "half the amount arrived"))


@case("A4", "Event without a valid signature", "حدث بدون توقيع صحيح")
async def a4(s: Session, r: CaseResult):
    c = s.new_customer("a4")
    price, amount = s.credits_price()
    # A forged "paid" story built in a throwaway world: no money moved.
    fake = World(customers=dict(s.world.customers), prices=dict(s.world.prices))
    p = fake.start_purchase(c.stripe_id, price, amount)
    forged = fake.pay_card(p)
    statuses = []
    for e in forged:
        a = await s.sender.post(e, secret="whsec_wrong_secret_par")
        b = await s.sender.post(e, signature="")
        statuses += [a.status, b.status]
    r.evidence.append(f"forged events sent with a wrong secret and with no signature; "
                      f"HTTP statuses: {statuses}")
    accepted = [x for x in statuses if x is not None and 200 <= x < 300]
    if accepted:
        r.notes.append(f"{len(accepted)} forged requests got a 2xx answer")
    r.checks.append(s.check(c, "after forged events"))


@case("A5", "Visiting the success page without paying", "زيارة صفحة النجاح بدون دفع")
async def a5(s: Session, r: CaseResult):
    c = s.new_customer("a5")
    path = s.cfg.app.get("success_path")
    if not path:
        r.checks.append(s.not_tested(c, "success page", "app.success_path is not set in the settings file"))
        return
    import aiohttp
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)  # opened, never paid
    url = f"http://{s.env.web_ip}:{s.cfg.app['port']}" + path.format(session_id=p.checkout_session)
    async with aiohttp.ClientSession() as http:
        async with http.get(url) as resp:
            r.evidence.append(f"GET {path} -> {resp.status}")
    r.checks.append(s.check(c, "after visiting the success page"))


@case("A6", "One customer's payment does not give another customer anything",
      "دفع عميل لا يعطي عميلًا آخر")
async def a6(s: Session, r: CaseResult):
    payer, other = s.new_customer("a6payer"), s.new_customer("a6other")
    price, amount = s.credits_price()
    p = s.world.start_purchase(payer.stripe_id, price, amount)
    await s.deliver(s.world.pay_card(p))
    r.checks.append(s.check(payer, "payer"))
    r.checks.append(s.check(other, "other customer"))


# ------------------------------------------------------------------ group B
@case("B1", "The same event twice", "الحدث نفسه مرتين")
async def b1(s: Session, r: CaseResult):
    c = s.new_customer("b1")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_card(p)
    await s.deliver(evts)
    await s.deliver(evts)
    r.evidence.append(f"every event delivered twice: {ev_summary(evts)}")
    r.checks.append(s.check(c, "after duplicates"))
    if s.has_subscription:
        c2 = s.new_customer("b1sub")
        price2, amount2 = s.subscription_price()
        sub, evts2 = s.world.subscribe(c2.stripe_id, price2, amount2)
        await s.deliver(evts2)
        await s.deliver(evts2)
        r.checks.append(s.check(c2, "subscription, after duplicates"))


@case("B2", "Two copies at the same instant", "نسختان في اللحظة نفسها")
async def b2(s: Session, r: CaseResult):
    c = s.new_customer("b2")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_card(p)
    codes = []
    for e in evts:
        got = await s.post_together(e, copies=2)
        codes.append((e["type"], [a.status for a in got]))
        if not any(a.status is not None and 200 <= a.status < 300 for a in got):
            await s.deliver([e])  # Stripe would retry
    r.evidence.append(f"pairs sent together: {codes}")
    r.checks.append(s.check(c, "after simultaneous copies"))


@case("B3", "Two different events for the same payment", "حدثان مختلفان للدفعة نفسها")
async def b3(s: Session, r: CaseResult):
    c = s.new_customer("b3")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_card(p)
    # invoice.payment_succeeded before invoice.paid: same invoice, two event ids
    order = sorted(evts, key=lambda e: {"invoice.payment_succeeded": 0, "invoice.paid": 1}.get(e["type"], -1))
    await s.deliver(order)
    r.evidence.append(f"delivered: {ev_summary(order)}")
    r.checks.append(s.check(c, "after both invoice events"))


@case("B4", "Late delivery", "وصول متأخر")
async def b4(s: Session, r: CaseResult):
    c = s.new_customer("b4")
    price, amount = s.credits_price()
    first = s.world.start_purchase(c.stripe_id, price, amount)
    e1 = s.world.pay_card(first)
    second = s.world.start_purchase(c.stripe_id, price, amount)
    e2 = s.world.pay_card(second)
    await s.deliver(e2)
    await s.deliver(e1)
    r.evidence.append("second purchase delivered first; the first purchase's events arrived late")
    r.checks.append(s.check(c, "after the late events"))


@case("B5", "Reverse order", "ترتيب معكوس")
async def b5(s: Session, r: CaseResult):
    if not s.has_subscription:
        r.checks.append(s.not_tested(None, "reverse order", "access.subscription is not set"))
        return
    c = s.new_customer("b5")
    price, amount = s.subscription_price()
    sub, start = s.world.subscribe(c.stripe_id, price, amount)
    cancel = s.world.cancel_now(sub)
    order = cancel + list(reversed(start))
    await s.deliver(order)
    r.evidence.append(f"subscription started then canceled; delivered newest first: {ev_summary(order)}")
    r.checks.append(s.check(c, "after reversed delivery"))


@case("B6", "Never delivered", "لم يصل أبدًا")
async def b6(s: Session, r: CaseResult):
    c = s.new_customer("b6")
    price, amount = s.credits_price()
    p = s.world.start_purchase(c.stripe_id, price, amount)
    evts = s.world.pay_card(p)
    r.evidence.append(f"paid by card; none of the events arrived ({ev_summary(evts)})")
    r.notes.append("Stripe retries a failed delivery for up to three days. This case shows what the "
                   "customer has if every retry failed, e.g. a long outage. An app that grants access "
                   "only from webhooks fails it; the usual remedies are fulfilling from the success "
                   "page as well, or a regular reconciliation against Stripe.")
    r.checks.append(s.check(c, "after the lost events"))


# ------------------------------------------------------------------ group C
async def trace_steps(s: Session, events: list[dict]) -> list[list[Step]]:
    """Run a normal delivery and record the app's database steps per event."""
    per_event = []
    for e in events:
        s.env.proxy.start_recording()
        await s.deliver([e])
        per_event.append(s.env.proxy.stop_recording())
    return per_event


async def kill_at(s: Session, events: list[dict], index: int, step: Step, when: str
                  ) -> tuple[bool, str, list[str]]:
    """Deliver events[:index], stop the app at `step` of events[index], restart,
    redeliver everything from events[index]. Returns (proof_ok, proof_note, evidence)."""
    proxy, evidence = s.env.proxy, []
    await s.deliver(events[:index])
    arm = proxy.arm_fault(step.sql, step.occurrence, when)
    post = asyncio.create_task(s.sender.post(events[index], timeout=60))
    trig = asyncio.create_task(arm.triggered.wait())
    done, _ = await asyncio.wait({post, trig}, return_when=asyncio.FIRST_COMPLETED)
    if trig not in done:
        trig.cancel()
        proxy.disarm()
        a = post.result()
        return False, f"the step was not reached; the event got HTTP {a.status}", evidence
    state = await s.env.kill_app()
    proxy.drop_all()
    proxy.disarm()
    a = await post
    evidence.append(f"app stopped {when} step #{step.seq + 1} of {events[index]['type']} "
                    f"(occurrence {step.occurrence}): running={state['running']}, "
                    f"exit={state['exit_code']}; step reached database={arm.forwarded}, "
                    f"finished={arm.completed}; the request got {a.status or a.error}")
    proof = (not state["running"]) and (
        (when == "before" and not arm.forwarded) or (when == "after" and arm.completed))
    note = "" if proof else "the app did not stop as asked, or the step state is not what was asked"
    await s.restart_app()
    await s.deliver(events[index:])
    return proof, note, evidence


@case("C1", "Stop before and after every database step, then redeliver",
      "إيقاف قبل كل خطوة وبعدها ثم إعادة الإرسال")
async def c1(s: Session, r: CaseResult):
    price, amount = s.credits_price()
    t = s.new_customer("c1trace")
    tp = s.world.start_purchase(t.stripe_id, price, amount)
    traced = await trace_steps(s, s.world.pay_card(tp))
    r.evidence.append("steps per event: " + "; ".join(
        f"{i}:{len(st)}" for i, st in enumerate(traced)))
    total = sum(len(x) for x in traced) * 2
    r.points_total = total
    for i, steps in enumerate(traced):
        for st in steps:
            for when in ("before", "after"):
                c = s.new_customer("c1")
                p = s.world.start_purchase(c.stripe_id, price, amount)
                evts = s.world.pay_card(p)
                label = f"{when} step {st.seq + 1} of event {i + 1} ({evts[i]['type']}): {st.sql[:90]}"
                try:
                    proof, note, ev = await kill_at(s, evts, i, st, when)
                except DeliveryFailed as e:
                    r.checks.append(s.not_tested(c, label, str(e)))
                    continue
                r.evidence += ev
                chk = s.check(c, label, proof_ok=proof, proof_note=note)
                r.checks.append(chk)
                if chk.judgement.verdict == Verdict.BUG:
                    r.points_bug += 1


@case("C2", "Database unreachable while the app runs", "انقطاع قاعدة البيانات والتطبيق يعمل")
async def c2(s: Session, r: CaseResult):
    price, amount = s.credits_price()
    n = len(s.world.pay_card(s.world.start_purchase(s.new_customer("c2probe").stripe_id, price, amount)))
    for i in range(n):
        c = s.new_customer("c2")
        p = s.world.start_purchase(c.stripe_id, price, amount)
        evts = s.world.pay_card(p)
        await s.deliver(evts[:i])
        s.env.proxy.begin_outage()
        a = await s.sender.post(evts[i], timeout=60)
        s.env.proxy.end_outage()
        proof = not (a.status is not None and 200 <= a.status < 300)
        r.evidence.append(f"outage during {evts[i]['type']}: request got {a.status or a.error}")
        await s.sender.ready()
        try:
            await s.deliver(evts[i:])
        except DeliveryFailed as e:
            r.checks.append(s.not_tested(c, f"outage during {evts[i]['type']}", str(e)))
            continue
        note = ("the app answered 2xx while the database was unreachable, so this event "
                "does not touch the database")
        chk = s.check(c, f"outage during {evts[i]['type']}")
        if not proof and chk.judgement.verdict == Verdict.OK:
            r.notes.append(f"{evts[i]['type']}: {note}")
        r.checks.append(chk)
