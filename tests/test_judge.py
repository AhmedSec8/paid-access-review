"""The judge, given known situations, must reach the known verdict."""

from paid_access_review.judge import Actual, Verdict, expect, judge
from paid_access_review.world import World

PRODUCTS = {"price_c10": {"credits": 10, "amount": 990},
            "price_hobby": {"subscription": "hobby", "amount": 499}}


def world_with_customer():
    w = World()
    c = w.add_customer("x@customers.example")
    return w, c


def verdict(w, c, credits, subscribed=False, policy=None, baseline=3, **kw):
    exp = expect(w, c.id, baseline, PRODUCTS, policy or {})
    return judge(exp, Actual(credits=credits, subscribed=subscribed), **kw).verdict


def test_paid_and_got_it():
    w, c = world_with_customer()
    w.pay_card(w.start_purchase(c.id, "price_c10", 990))
    assert verdict(w, c, 13) == Verdict.OK


def test_paid_and_got_nothing_is_a_bug():
    w, c = world_with_customer()
    w.pay_card(w.start_purchase(c.id, "price_c10", 990))
    assert verdict(w, c, 3) == Verdict.BUG


def test_paid_once_got_twice_is_a_bug():
    w, c = world_with_customer()
    w.pay_card(w.start_purchase(c.id, "price_c10", 990))
    assert verdict(w, c, 23) == Verdict.BUG


def test_not_paid_got_nothing():
    w, c = world_with_customer()
    w.abandon(w.start_purchase(c.id, "price_c10", 990))
    assert verdict(w, c, 3) == Verdict.OK
    assert verdict(w, c, 13) == Verdict.BUG


def test_case_that_did_not_run_is_never_ok():
    w, c = world_with_customer()
    exp = expect(w, c.id, 3, PRODUCTS, {})
    assert judge(exp, None, ran=False).verdict == Verdict.NOT_TESTED
    assert judge(exp, Actual(3, False), proof_ok=False).verdict == Verdict.NOT_TESTED


def test_refund_without_policy_needs_decision_unless_impossible():
    w, c = world_with_customer()
    p = w.start_purchase(c.id, "price_c10", 990)
    w.pay_card(p)
    w.refund(p)
    assert verdict(w, c, 13) == Verdict.NEEDS_DECISION  # kept
    assert verdict(w, c, 3) == Verdict.NEEDS_DECISION   # removed
    assert verdict(w, c, 23) == Verdict.BUG             # neither


def test_refund_with_policy():
    w, c = world_with_customer()
    p = w.start_purchase(c.id, "price_c10", 990)
    w.pay_card(p)
    w.refund(p)
    assert verdict(w, c, 3, policy={"refund_full": "remove"}) == Verdict.OK
    assert verdict(w, c, 13, policy={"refund_full": "remove"}) == Verdict.BUG
    assert verdict(w, c, 13, policy={"refund_full": "keep"}) == Verdict.OK


def test_pending_bank_debit():
    w, c = world_with_customer()
    p = w.start_purchase(c.id, "price_c10", 990)
    w.pay_sepa_start(p)
    assert verdict(w, c, 3, policy={"bank_debit_pending": "no_access"}) == Verdict.OK
    assert verdict(w, c, 13, policy={"bank_debit_pending": "no_access"}) == Verdict.BUG
    assert verdict(w, c, 13) == Verdict.NEEDS_DECISION
    w.pay_sepa_succeed(p)
    assert verdict(w, c, 13, policy={"bank_debit_pending": "no_access"}) == Verdict.OK


def test_used_credits_are_subtracted():
    w, c = world_with_customer()
    p = w.start_purchase(c.id, "price_c10", 990)
    w.pay_card(p)
    p.used_credits = 4
    assert verdict(w, c, 9) == Verdict.OK
    assert verdict(w, c, 13) == Verdict.BUG


def test_canceled_subscription_still_active_is_a_bug():
    w, c = world_with_customer()
    s, _ = w.subscribe(c.id, "price_hobby", 499)
    assert verdict(w, c, 3, subscribed=True) == Verdict.OK
    w.cancel_now(s)
    # canceled at once, paid period still running: the owner decides
    assert verdict(w, c, 3, subscribed=True) == Verdict.NEEDS_DECISION
    assert verdict(w, c, 3, subscribed=True, policy={"subscription_canceled_now": "no_access"}) == Verdict.BUG
    assert verdict(w, c, 3, subscribed=False, policy={"subscription_canceled_now": "no_access"}) == Verdict.OK


def test_cancel_at_period_end_keeps_access_until_the_end():
    w, c = world_with_customer()
    s, _ = w.subscribe(c.id, "price_hobby", 499)
    w.cancel_at_period_end(s)
    assert verdict(w, c, 3, subscribed=True) == Verdict.OK
    w.period_ends(s)
    assert verdict(w, c, 3, subscribed=True) == Verdict.BUG


def test_missing_customer_row_is_a_bug():
    w, c = world_with_customer()
    w.pay_card(w.start_purchase(c.id, "price_c10", 990))
    exp = expect(w, c.id, 3, PRODUCTS, {})
    assert judge(exp, Actual(credits=None, subscribed=None)).verdict == Verdict.BUG
