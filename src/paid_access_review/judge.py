"""What each customer should have, and the verdict.

What a customer should have is worked out from the money in `World` and the
owner's written policy. The app is never asked. When the policy does not say
what to do (for example after a refund), every reasonable answer is kept, and
the verdict becomes NEEDS_DECISION unless the app's state matches none of them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .reasons import say
from .world import World


class Verdict(str, Enum):
    OK = "ok"                          # سليم
    BUG = "bug"                        # خلل
    NOT_TESTED = "not_tested"          # لم يُفحص
    NEEDS_DECISION = "needs_decision"  # يحتاج قرار صاحب المشروع


VERDICT_AR = {
    Verdict.OK: "سليم",
    Verdict.BUG: "خلل",
    Verdict.NOT_TESTED: "لم يُفحص",
    Verdict.NEEDS_DECISION: "يحتاج قرارك",
}
VERDICT_EN = {
    Verdict.OK: "OK",
    Verdict.BUG: "Bug",
    Verdict.NOT_TESTED: "Not tested",
    Verdict.NEEDS_DECISION: "Needs your decision",
}

POLICY_KEYS = {
    "bank_debit_pending": ("access", "no_access"),
    "refund_full": ("remove", "keep"),
    "refund_partial": ("remove", "keep"),
    "dispute_open": ("remove", "keep"),
    "dispute_lost": ("remove", "keep"),
    "subscription_past_due": ("access", "no_access"),
    "subscription_canceled_now": ("access", "no_access"),  # access = keep until the paid period ends
}


@dataclass
class Expectation:
    credits: set[int]                 # every acceptable credits value
    subscribed: set[bool]             # every acceptable "has subscription access"
    plan: str | None = None           # expected plan when access is certain
    questions: list[str] = field(default_factory=list)


def _options(policy: dict[str, str], key: str, when_yes: Any, when_no: Any,
             question: str, questions: list[str]) -> set:
    """Map a policy choice to the set of acceptable outcomes."""
    choice = policy.get(key)
    if choice in ("keep", "access"):
        return {when_yes}
    if choice in ("remove", "no_access"):
        return {when_no}
    if question not in questions:
        questions.append(question)
    return {when_yes, when_no}


def expect(world: World, customer_id: str, baseline_credits: int,
           products: dict[str, dict], policy: dict[str, str]) -> Expectation:
    questions: list[str] = []
    credit_sets: list[set[int]] = [{baseline_credits}]
    used = 0
    for p in world.purchases.values():
        if p.customer != customer_id or p.subscription:
            continue
        used += p.used_credits
        n = int(products.get(p.price, {}).get("credits", 0))
        if n == 0:
            continue
        if p.state == "pending":
            credit_sets.append(_options(policy, "bank_debit_pending", n, 0,
                                        "bank_debit_pending", questions))
        elif p.state != "paid":
            credit_sets.append({0})
        elif p.dispute == "lost":
            credit_sets.append(_options(policy, "dispute_lost", n, 0, "dispute_lost", questions))
        elif p.dispute == "needs_response":
            credit_sets.append(_options(policy, "dispute_open", n, 0, "dispute_open", questions))
        elif p.amount_refunded >= p.amount:
            credit_sets.append(_options(policy, "refund_full", n, 0, "refund_full", questions))
        elif p.amount_refunded > 0:
            credit_sets.append(_options(policy, "refund_partial", n, 0, "refund_partial", questions))
        else:
            credit_sets.append({n})

    totals = {0}
    for s in credit_sets:
        totals = {a + b for a in totals for b in s}
    totals = {t - used for t in totals}

    sub_values: set[bool] = {False}
    plan = None
    for s in world.subscriptions.values():
        if s.customer != customer_id:
            continue
        paid = next((p for p in world.purchases.values() if p.subscription == s.id), None)
        if s.status in ("active", "trialing"):
            # Giving the money back does not end a subscription at Stripe; whether access ends is the owner's call.
            if paid and paid.dispute == "lost":
                this = _options(policy, "dispute_lost", True, False, "dispute_lost", questions)
            elif paid and paid.dispute == "needs_response":
                this = _options(policy, "dispute_open", True, False, "dispute_open", questions)
            elif paid and paid.amount_refunded >= paid.amount:
                this = _options(policy, "refund_full", True, False, "refund_full", questions)
            elif paid and paid.amount_refunded:
                this = _options(policy, "refund_partial", True, False, "refund_partial", questions)
            else:
                this = {True}
        elif s.status == "past_due":
            this = _options(policy, "subscription_past_due", True, False,
                            "subscription_past_due", questions)
        elif s.status == "canceled" and s.ended_early and s.current_period_end > world.real_now():
            this = _options(policy, "subscription_canceled_now", True, False,
                            "subscription_canceled_now", questions)
        else:
            this = {False}
        if this == {True}:
            plan = products.get(s.price, {}).get("subscription")
        sub_values = {a or b for a in sub_values for b in this}

    return Expectation(credits=totals, subscribed=sub_values,
                       plan=plan if sub_values == {True} else None, questions=questions)


@dataclass
class Actual:
    credits: int | None
    subscribed: bool | None
    plan: str | None = None


@dataclass
class Judgement:
    verdict: Verdict
    reasons: list[str]
    expected: dict[str, Any]
    actual: dict[str, Any]
    questions: list[str] = field(default_factory=list)


def judge(exp: Expectation, act: Actual | None, *, ran: bool = True,
          proof_ok: bool = True, proof_note: str = "", check_subscription: bool = True,
          check_plan: bool = True) -> Judgement:
    expected = {"credits": sorted(exp.credits), "subscribed": sorted(exp.subscribed),
                "plan": exp.plan}
    if not ran or act is None:
        return Judgement(Verdict.NOT_TESTED, [proof_note or "the case did not run"], expected, {})
    actual = {"credits": act.credits, "subscribed": act.subscribed, "plan": act.plan}
    if not proof_ok:
        return Judgement(Verdict.NOT_TESTED, [proof_note or "the fault could not be proven"],
                         expected, actual)
    reasons: list[str] = []
    if act.credits not in exp.credits:
        reasons.append(say("credits", e=sorted(exp.credits), f=act.credits))
    if check_subscription and act.subscribed not in exp.subscribed:
        reasons.append(say("subscription", e=sorted(exp.subscribed), f=act.subscribed))
    if (check_subscription and check_plan and exp.plan is not None and act.subscribed
            and act.plan is not None and act.plan != exp.plan):
        reasons.append(say("plan", e=exp.plan, f=act.plan))
    if reasons:
        return Judgement(Verdict.BUG, reasons, expected, actual, list(exp.questions))
    if exp.questions:
        return Judgement(Verdict.NEEDS_DECISION, [say("policy", q=q) for q in exp.questions],
                         expected, actual, list(exp.questions))
    return Judgement(Verdict.OK, [], expected, actual)
