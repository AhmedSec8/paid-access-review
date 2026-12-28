"""The plan's worked example for restoring a backup, re-done as a test of the judge.

One customer, up to three purchases; each purchase may later be refunded
(policy: refund removes the credits). For every order of those events and
every point where a backup could have been taken, restoring the backup loses
the events after that point. The plan counted 1,022 restores that leave the
customer wrong, 136 of them with a correct-looking total; in all 136, replaying
only the payments leaves the customer wrong and replaying every lost event in
order makes them right.

This test builds each case with `World`, applies each state to a perfect app
model, and asks the judge. It checks the judge, not a real app.
"""

import itertools

from paid_access_review.judge import Actual, Verdict, expect, judge
from paid_access_review.world import World

PRODUCTS = {"p": {"credits": 10, "amount": 1000}}
POLICY = {"refund_full": "remove"}


def orders(n, refunds):
    evs = [("pay", i) for i in range(n)] + [("ref", i) for i in range(n) if refunds[i]]
    for perm in itertools.permutations(evs):
        if all(perm.index(("pay", i)) < perm.index(("ref", i)) for i in range(n) if refunds[i]):
            yield perm


def perfect_app(events) -> tuple[int, frozenset]:
    """Credits and per-purchase entitlement of an app that handles refunds correctly."""
    owned = set()
    for kind, i in events:
        owned.add(i) if kind == "pay" else owned.discard(i)
    return 10 * len(owned), frozenset(owned)


def test_backup_restore_counts_match_the_plan():
    wrong = same_total = payments_only_wrong = replay_all_right = 0
    for n in range(1, 4):
        for refunds in itertools.product([False, True], repeat=n):
            for order in orders(n, refunds):
                w = World()
                c = w.add_customer("g@customers.example")
                purchases = [w.start_purchase(c.id, "p", 1000) for _ in range(n)]
                for kind, i in order:
                    (w.pay_card if kind == "pay" else w.refund)(purchases[i])
                exp = expect(w, c.id, 0, PRODUCTS, POLICY)
                full_credits, full_owned = perfect_app(order)
                assert judge(exp, Actual(full_credits, False)).verdict == Verdict.OK
                for k in range(len(order) + 1):
                    credits, owned = perfect_app(order[:k])
                    if owned == full_owned:
                        continue
                    wrong += 1
                    if credits != full_credits:
                        assert judge(exp, Actual(credits, False)).verdict == Verdict.BUG
                        continue
                    same_total += 1
                    # Limit, stated plainly: from totals alone the judge cannot see
                    # these. Only an `items` query (one row per purchase) can.
                    assert judge(exp, Actual(credits, False)).verdict == Verdict.OK
                    lost = order[k:]
                    pay_only = perfect_app(list(order[:k]) + [e for e in lost if e[0] == "pay"])
                    if judge(exp, Actual(pay_only[0], False)).verdict == Verdict.BUG:
                        payments_only_wrong += 1
                    replay_all = perfect_app(list(order[:k]) + list(lost))
                    if judge(exp, Actual(replay_all[0], False)).verdict == Verdict.OK:
                        replay_all_right += 1
    assert wrong == 1022
    assert same_total == 136
    assert payments_only_wrong == 136
    assert replay_all_right == 136
