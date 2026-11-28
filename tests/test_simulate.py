"""Level 3 / C2: the pure simulation engine (app/engine/simulate.py). No database, no HTTP."""
import json
import pathlib
import random

import pytest

from app.engine.index import PreparedRules
from app.engine.models import Cart
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from app.engine.simulate import OrderOutcome, SimOrder, simulate
from tests.helpers import L, mk_cart, rules_of

GOLDEN = [c for f in sorted((pathlib.Path(__file__).parent / "golden").glob("golden_*.json"))
          for c in json.loads(f.read_text())]


def ids_of(quote: dict) -> tuple:
    return tuple(sorted({a["rule"] for a in quote["applied"]}))


# ------------------------------------------------------------- agrees with the live pricing path
@pytest.mark.parametrize("case", GOLDEN, ids=[c["id"] for c in GOLDEN])
def test_golden_cart_simulates_to_its_hand_computed_total(case):
    """Independent oracle: the 40 golden carts carry hand-computed totals and applied rules."""
    cart = Cart.model_validate(case["cart"])
    res = simulate([SimOrder(case["id"], cart)], parse_rules(case["rules"]))
    (o,) = res.outcomes
    assert o.draft_total == case["expected"]["total"], case["note"]
    assert o.draft_rules == tuple(sorted(set(case["expected"]["applied"])))
    assert o.optimal is True and o.delta is None and o.baseline_total is None


def _random_world(seed: int):
    rnd = random.Random(seed)
    skus = [f"s{i}" for i in range(6)]
    raw = []
    for i in range(rnd.randint(2, 6)):
        kind = rnd.choice(["pct", "fixed", "bxgy", "bundle", "order"])
        rid = f"R{i}"
        if kind == "pct":
            raw.append({"id": rid, "type": "percentage_discount", "target": {"sku": rnd.choice(skus)},
                        "percent": rnd.randint(5, 60), "priority": rnd.randint(0, 3)})
        elif kind == "fixed":
            raw.append({"id": rid, "type": "fixed_discount", "target": {"sku": rnd.choice(skus)},
                        "amount": rnd.randint(50, 900)})
        elif kind == "bxgy":
            a, b = rnd.sample(skus, 2)
            raw.append({"id": rid, "type": "buy_x_get_y", "buy": {"sku": a, "qty": rnd.randint(1, 2)},
                        "get": {"sku": b, "qty": 1}})
        elif kind == "bundle":
            a, b = rnd.sample(skus, 2)
            raw.append({"id": rid, "type": "bundle_price",
                        "items": [{"sku": a, "qty": 1}, {"sku": b, "qty": 1}], "price": rnd.randint(500, 2500)})
        else:
            raw.append({"id": rid, "type": "order_threshold", "min_spend": rnd.randint(0, 5000),
                        "percent": rnd.randint(1, 30)})
    carts = [mk_cart([L(s, rnd.randint(100, 3000), rnd.randint(1, 3)) for s in rnd.sample(skus, rnd.randint(1, 5))])
             for _ in range(8)]
    return raw, carts


@pytest.mark.parametrize("seed", range(25))
def test_simulated_totals_and_rules_equal_price_cart(seed):
    raw, carts = _random_world(seed)
    rules = parse_rules(raw)
    res = simulate([SimOrder(f"o{i}", c) for i, c in enumerate(carts)], rules)
    for c, o in zip(carts, res.outcomes):
        q = price_cart(c, rules)
        assert (o.draft_total, o.draft_rules, o.subtotal, o.optimal) == (
            q["final_total"], ids_of(q), q["subtotal"], q["optimal"])


# ------------------------------------------------------------- baseline comparison
def _orders_with_baseline(carts, baseline_rules):
    out = []
    for i, c in enumerate(carts):
        q = price_cart(c, baseline_rules)
        out.append(SimOrder(f"o{i}", c, q["final_total"], ids_of(q)))
    return out


def test_identity_draft_gives_zero_delta():
    raw, carts = _random_world(7)
    rules = parse_rules(raw)
    res = simulate(_orders_with_baseline(carts, rules), rules)
    s = res.summary
    assert s.total_delta == 0 and s.orders_changed == s.orders_cheaper == s.orders_costlier == 0
    assert all(o.delta == 0 and not o.rules_gained and not o.rules_lost for o in res.outcomes)
    assert s.baseline_total == s.draft_total and s.orders == s.orders_compared == len(carts)
    assert res.largest_changes() == ()


def test_hand_computed_draft_vs_baseline():
    """A: 2 shirts@2000. B: 1 cap@1000. C: shirt@2000 + cap@1000.
    Baseline OLD = 10% off shirts, draft NEW = 25% off shirts."""
    carts = [mk_cart([L("shirt", 2000, 2)]), mk_cart([L("cap", 1000)]), mk_cart([L("shirt", 2000), L("cap", 1000)])]
    old = parse_rules([{"id": "OLD", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}])
    new = parse_rules([{"id": "NEW", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 25}])
    base = _orders_with_baseline(carts, old)
    assert [(o.baseline_total, o.baseline_rules) for o in base] == [(3600, ("OLD",)), (1000, ()), (2800, ("OLD",))]

    res = simulate(base, new)
    assert [o.draft_total for o in res.outcomes] == [3000, 1000, 2500]
    assert [o.delta for o in res.outcomes] == [-600, 0, -300]
    assert res.outcomes[0].rules_gained == ("NEW",) and res.outcomes[0].rules_lost == ("OLD",)
    assert res.outcomes[1].rules_gained == res.outcomes[1].rules_lost == ()
    s = res.summary
    assert (s.orders, s.orders_compared, s.orders_changed, s.orders_cheaper, s.orders_costlier) == (3, 3, 2, 2, 0)
    assert (s.baseline_total, s.draft_total, s.total_delta) == (7400, 6500, -900)
    assert s.rule_usage == (("NEW", 2, 0), ("OLD", 0, 2))
    assert s.as_dict()["rule_usage"] == [
        {"rule": "NEW", "draft_orders": 2, "baseline_orders": 0, "change": 2},
        {"rule": "OLD", "draft_orders": 0, "baseline_orders": 2, "change": -2}]


def test_draft_that_removes_a_discount_makes_orders_costlier():
    carts = [mk_cart([L("shirt", 2000, 2)])]
    old = parse_rules([{"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}])
    res = simulate(_orders_with_baseline(carts, old), parse_rules([]))
    (o,) = res.outcomes
    assert (o.baseline_total, o.draft_total, o.delta, o.rules_lost) == (2000, 4000, 2000, ("P",))
    assert (res.summary.orders_costlier, res.summary.orders_cheaper, res.summary.total_delta) == (1, 0, 2000)


def test_orders_without_a_baseline_are_priced_but_excluded_from_delta_totals():
    cart = mk_cart([L("shirt", 2000)])
    rules = parse_rules([{"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}])
    res = simulate([SimOrder("a", cart), SimOrder("b", cart, baseline_total=2000, baseline_rules=())], rules)
    a, b = res.outcomes
    assert (a.draft_total, a.baseline_total, a.delta) == (1000, None, None)
    assert (b.draft_total, b.delta, b.rules_gained) == (1000, -1000, ("P",))
    s = res.summary
    assert (s.orders, s.orders_compared, s.baseline_total, s.draft_total, s.total_delta) == (2, 1, 2000, 1000, -1000)
    assert s.total_delta == s.draft_total - s.baseline_total
    # usage counts are NOT comparable when only some orders carry baseline rules -> no "change" field
    assert s.orders_with_baseline_rules == 1
    assert "change" not in s.as_dict()["rule_usage"][0]


def test_no_baselines_at_all_reports_draft_usage_only():
    rules = parse_rules([{"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}])
    s = simulate([SimOrder("a", mk_cart([L("shirt", 2000)]))], rules).summary
    assert (s.orders_compared, s.baseline_total, s.draft_total, s.total_delta) == (0, 0, 0, 0)
    assert s.as_dict()["rule_usage"] == [{"rule": "P", "draft_orders": 1}]


def test_empty_batch():
    res = simulate([], parse_rules([]))
    assert res.outcomes == () and res.summary.orders == 0 and res.summary.total_delta == 0
    assert res.summary.rule_usage == ()


# ------------------------------------------------------------- largest changes
def test_largest_changes_sorted_by_abs_delta_then_order_id_and_exclude_unchanged():
    def o(oid, delta):
        return OrderOutcome(oid, 0, 0, (), True, baseline_total=0, delta=delta)
    from app.engine.simulate import SimulationResult, _summarise
    outs = (o("b", -50), o("a", 50), o("c", 0), o("d", 200), o("e", -10))
    r = SimulationResult(outs, _summarise(outs))
    assert [x.order_id for x in r.largest_changes()] == ["d", "a", "b", "e"]   # |50| tie -> "a" before "b"
    assert [x.order_id for x in r.largest_changes(2)] == ["d", "a"]
    assert r.largest_changes(0) == ()


# ------------------------------------------------------------- determinism, inputs, safety
def test_deterministic_ordered_and_independent_of_rule_input_order():
    raw, carts = _random_world(11)
    orders = [SimOrder(f"o{i}", c) for i, c in enumerate(carts)]
    first = simulate(orders, parse_rules(raw))
    assert simulate(orders, parse_rules(raw)) == first
    assert simulate(orders, parse_rules(list(reversed(raw)))).outcomes == first.outcomes
    assert [o.order_id for o in first.outcomes] == [f"o{i}" for i in range(len(carts))]


def test_accepts_a_generator_and_does_not_mutate_carts():
    raw, carts = _random_world(3)
    before = [c.model_dump_json() for c in carts]
    res = simulate((SimOrder(f"o{i}", c) for i, c in enumerate(carts)), parse_rules(raw))
    assert res.summary.orders == len(carts)
    assert [c.model_dump_json() for c in carts] == before


def test_mismatched_prepared_rules_are_ignored_not_trusted():
    raw, carts = _random_world(5)
    rules = parse_rules(raw)
    other = PreparedRules(parse_rules([]))
    orders = [SimOrder(f"o{i}", c) for i, c in enumerate(carts)]
    assert simulate(orders, rules, prepared=other) == simulate(orders, rules)
    assert simulate(orders, rules, prepared=PreparedRules(rules)) == simulate(orders, rules)


def test_evaluation_cap_is_reported_as_not_optimal():
    # 2 shirts@2000 + cap@1000: buy-2-shirts-get-cap vs 40% off shirts needs more than one evaluation.
    cart = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])
    rules = parse_rules([
        {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
        {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}])
    full = simulate([SimOrder("o", cart)], rules)
    capped = simulate([SimOrder("o", cart)], rules, max_evaluations=1)
    assert full.summary.orders_not_optimal == 0
    assert capped.summary.orders_not_optimal == 1 and capped.outcomes[0].optimal is False


def test_once_per_30_days_uses_the_redemption_history_stored_on_the_cart():
    rule = parse_rules([{"id": "O1", "type": "once_per_30_days", "percent": 20, "target": {"sku": "s0"}}])
    fresh = mk_cart([L("s0", 2000)], customer={"customer_id": "c1"})
    used = mk_cart([L("s0", 2000)], customer={"customer_id": "c1", "redemptions": {"O1": "2026-11-20T10:00:00Z"}})
    old = mk_cart([L("s0", 2000)], customer={"customer_id": "c1", "redemptions": {"O1": "2026-09-01T10:00:00Z"}})
    res = simulate([SimOrder("fresh", fresh), SimOrder("used", used), SimOrder("old", old)], rule)
    assert [o.draft_total for o in res.outcomes] == [1600, 2000, 1600]


def test_as_dict_is_json_serialisable():
    raw, carts = _random_world(9)
    rules = parse_rules(raw)
    res = simulate(_orders_with_baseline(carts, rules), rules)
    json.dumps([o.as_dict() for o in res.outcomes])
    json.dumps(res.summary.as_dict())
    d = res.outcomes[0].as_dict()
    assert {"order_id", "draft_total", "baseline_total", "delta", "rules_gained", "rules_lost"} <= set(d)
