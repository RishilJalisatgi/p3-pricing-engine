"""C1 tests: exactness (vs. an independent brute force), non-greedy, tie-break, cap."""
import itertools
import random

import pytest

from app.engine.optimizer import optimize
from tests.helpers import L, mk_cart, rules_of

X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
SHIRTS_CAP = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])


def run(cart, *raw, **kw):
    rs, _ = rules_of(*raw)
    return optimize(cart, rs, **kw)


def test_spec_greedy_example_total_3400_in_any_rule_order():
    for order in ([X, Y], [Y, X]):
        r = run(SHIRTS_CAP, *order)
        assert r.priced.total == 3400 and r.optimal
        assert [(a.rule_id, a.saving, a.units) for a in r.priced.applied] == [("Y", 1600, ("shirt#1", "shirt#2"))]


def test_no_rules_and_no_eligible_rules():
    r = run(SHIRTS_CAP)
    assert r.priced.total == 5000 and r.optimal and r.nodes == 1
    r = run(SHIRTS_CAP, {"id": "h", "type": "percentage_discount", "target": {"sku": "hat"}, "percent": 10})
    assert r.priced.total == 5000 and [x.rule_id for x in r.rejections] == ["h"]


def test_exclusivity_group_picks_lower_total():
    p = {"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"}
    q = {"id": "Q", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 15, "exclusivity_group": "g"}
    r = run(SHIRTS_CAP, p, q)
    assert r.priced.total == 5000 - 600 and {a.rule_id for a in r.priced.applied} == {"Q"}


def test_tie_break_priority_then_id_independent_of_input_order():
    a = {"id": "A", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"}
    b = {"id": "B", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"}
    for order in ([a, b], [b, a]):
        assert {x.rule_id for x in run(SHIRTS_CAP, *order).priced.applied} == {"A"}        # lower id
    for order in ([a, {**b, "priority": 5}], [{**b, "priority": 5}, a]):
        assert {x.rule_id for x in run(SHIRTS_CAP, *order).priced.applied} == {"B"}        # higher priority


def test_tie_break_is_stable_over_many_runs():
    a = {"id": "A", "type": "fixed_discount", "target": {"sku": "shirt"}, "amount": 400, "exclusivity_group": "g"}
    b = {"id": "B", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 20, "exclusivity_group": "g"}
    first = run(SHIRTS_CAP, a, b)
    for _ in range(100):
        assert run(SHIRTS_CAP, a, b) == first


def test_stackable_that_would_break_a_threshold_is_not_selected():
    s = {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True}
    t = {"id": "T", "type": "order_threshold", "min_spend": 4800, "amount": 500}
    # With S: subtotal 4600 < 4800 -> T fails, total 4600. Without S: T applies, total 4500.
    r = run(SHIRTS_CAP, s, t)
    assert r.priced.total == 4500 and {a.rule_id for a in r.priced.applied} == {"T"}


def test_item_discount_can_cost_you_an_order_threshold():
    y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
    t = {"id": "T", "type": "order_threshold", "min_spend": 4500, "amount": 2000}
    r = run(SHIRTS_CAP, y, t)      # Y alone 3400; T alone 3000 (best); Y+T impossible (3400<4500)
    assert r.priced.total == 3000 and {a.rule_id for a in r.priced.applied} == {"T"}


def test_stacking_applies_both_when_beneficial():
    y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
    s = {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True}
    o = {"id": "O", "type": "order_threshold", "min_spend": 1000, "percent": 10}
    r = run(SHIRTS_CAP, y, s, o)
    # shirts 1200,1200 -> stack 10% -> 1080,1080 ; cap 1000 ; subtotal 3160 ; order 10% -> 316
    assert r.priced.total == 3160 - 316 and {a.rule_id for a in r.priced.applied} == {"Y", "S", "O"}


def test_bxgy_repeats_and_bundle_beats_nothing():
    cart = mk_cart([L("shirt", 2000, 4), L("cap", 1000, 2)])
    r = run(cart, X)
    assert r.priced.total == 10000 - 2000
    b = {"id": "D", "type": "bundle_price", "items": [{"sku": "shirt", "qty": 1}, {"sku": "cap", "qty": 1}], "price": 2500}
    assert run(cart, b).priced.total == 10000 - 1000      # two bundles, 500 each


def test_nth_and_once_gates_decide_availability():
    cart = mk_cart([L("shirt", 2000, 1)], {"customer_id": "c", "visits_this_month": 2,
                                            "redemptions": {"O": "2026-11-20T00:00:00Z"}})
    n = {"id": "N", "type": "nth_visit", "n": 3, "percent": 50, "target": {"sku": "shirt"}}
    o = {"id": "O", "type": "once_per_30_days", "percent": 50}
    r = run(cart, n, o)
    assert r.priced.total == 2000 and {x.rule_id for x in r.rejections} == {"N", "O"}
    cart2 = mk_cart([L("shirt", 2000, 1)], {"customer_id": "c", "visits_this_month": 3})
    assert run(cart2, n, o).priced.total == 500   # N 50% -> 1000, then O 50% order-level -> 500


def test_evaluation_cap_reports_not_optimal():
    cart = mk_cart([L("shirt", 2000, 6), L("cap", 1000, 3)])
    rules = [X, Y, {"id": "Z", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100}]
    full = run(cart, *rules)
    assert full.optimal
    capped = run(cart, *rules, max_evaluations=3)
    assert not capped.optimal and capped.evaluations == 3
    assert capped.priced.total >= full.priced.total


def test_optimizer_is_pure_function_of_cart_and_rules():
    cart = mk_cart([L("shirt", 2000, 3), L("cap", 1000, 2), L("sock", 300, 4, "acc")])
    rules = [X, Y, {"id": "A", "type": "percentage_discount", "target": {"category": "acc"}, "percent": 25},
             {"id": "O", "type": "order_threshold", "min_spend": 3000, "percent": 5}]
    first = run(cart, *rules)
    assert all(run(cart, *rules) == first for _ in range(25))


# ---- independent brute force for per-unit rules (no shared code with the optimizer) ----
def brute_total(units, rules):
    """units: list of (sku, category, price); rules: dicts of percentage/fixed rules."""
    def saving(rule, price):
        if "percent" in rule:
            return min(price, (price * int(rule["percent"] * 100) + 5000) // 10000)
        return min(price, rule["amount"])

    def applies(rule, u):
        t = rule["target"]
        return u[0] == t["sku"] if "sku" in t else u[1] == t["category"]

    choices = [[None] + [i for i, r in enumerate(rules) if applies(r, u)] for u in units]
    best = None
    for assign in itertools.product(*choices):
        groups = {}
        ok = True
        for a in assign:
            g = rules[a].get("exclusivity_group") if a is not None else None
            if g is not None and groups.setdefault(g, a) != a:
                ok = False
                break
        if not ok:
            continue
        total = sum(u[2] - (saving(rules[a], u[2]) if a is not None else 0) for u, a in zip(units, assign))
        best = total if best is None else min(best, total)
    return best


@pytest.mark.parametrize("seed", range(60))
def test_matches_independent_brute_force_on_random_per_unit_carts(seed):
    rnd = random.Random(seed)
    lines, units = [], []
    for i in range(rnd.randint(1, 3)):
        sku, cat, price, qty = f"s{i}", rnd.choice(["a", "b"]), rnd.randint(1, 40) * 50, rnd.randint(1, 2)
        lines.append(L(sku, price, qty, cat))
        units += [(sku, cat, price)] * qty
    raw = []
    for j in range(rnd.randint(1, 4)):
        target = rnd.choice([{"sku": f"s{rnd.randint(0, 2)}"}, {"category": rnd.choice(["a", "b"])}])
        rule = {"id": f"r{j}", "target": target, "priority": rnd.randint(0, 3)}
        if rnd.random() < 0.5:
            rule.update(type="percentage_discount", percent=rnd.choice([5, 10, 12.5, 25, 40, 50]))
        else:
            rule.update(type="fixed_discount", amount=rnd.randint(1, 20) * 50)
        if rnd.random() < 0.6:
            rule["exclusivity_group"] = rnd.choice(["g", "h"])
        raw.append(rule)
    r = run(mk_cart(lines), *raw)
    assert r.optimal and r.priced.total == brute_total(units, raw), (seed, raw)
