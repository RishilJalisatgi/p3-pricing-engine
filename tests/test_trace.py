import json

from app.engine.optimizer import optimize
from app.engine.trace import build_trace
from tests.helpers import L, mk_cart, rules_of

X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
CART = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])


def trace(cart, *raw, version=None, **kw):
    rs, _ = rules_of(*raw)
    return build_trace(cart, rs, optimize(cart, rs, **kw), version, **({k: v for k, v in kw.items() if k == "max_evaluations"}))


def rej(t):
    return {r["rule"]: r for r in t["rejected"]}


def test_spec_trace_shape_greedy_example():
    t = trace(CART, X, Y, version=12)
    assert t["version"] == 12 and t["optimal"] is True
    assert t["applied"] == [{"rule": "Y", "kind": "unit", "units": ["shirt#1", "shirt#2"], "saving": 1600}]
    assert t["rejected"] == [{"rule": "X", "reason": "worse_total",
                              "detail": "best_total_with_rule=4000;units_consumed_by=Y"}]
    assert (t["subtotal"], t["final_discount"], t["final_total"]) == (5000, 1600, 3400)


def test_exclusivity_rejection_names_the_winner():
    p = {"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"}
    q = {"id": "Q", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 15, "exclusivity_group": "g"}
    t = trace(CART, p, q)
    assert [a["rule"] for a in t["applied"]] == ["Q"] and rej(t)["P"]["reason"] == "exclusive_with:Q"


def test_static_rejections_have_reason_and_detail():
    cart = mk_cart([L("shirt", 2000)], {"customer_id": "c", "visits_this_month": 2,
                                         "redemptions": {"O": "2026-11-20T00:00:00Z"}})
    n = {"id": "N", "type": "nth_visit", "n": 3, "percent": 10}
    o = {"id": "O", "type": "once_per_30_days", "percent": 10}
    t_ = {"id": "T", "type": "order_threshold", "min_spend": 99999, "percent": 10}
    h = {"id": "H", "type": "percentage_discount", "target": {"sku": "hat"}, "percent": 10}
    t = trace(cart, n, o, t_, h)
    r = rej(t)
    assert t["applied"] == [] and t["final_total"] == 2000
    assert r["N"] == {"rule": "N", "reason": "ineligible", "detail": "visit_2_is_not_visit_3"}
    assert r["O"]["reason"] == "ineligible" and r["O"]["detail"].startswith("already_redeemed_2026-11-20")
    assert r["T"]["reason"] == "threshold_not_met"
    assert r["H"]["detail"] == "no_matching_items"
    assert [x["rule"] for x in t["rejected"]] == ["H", "N", "O", "T"]      # sorted by id


def test_tie_loser_is_reported_as_tie_break_lost():
    a = {"id": "A", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"}
    b = {"id": "B", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}
    # same total either way, different groups -> both could apply, so use fixed one-unit cart for a real tie:
    cart = mk_cart([L("shirt", 2000)])
    t = trace(cart, a, {**b, "exclusivity_group": "g"})
    assert [x["rule"] for x in t["applied"]] == ["A"] and rej(t)["B"]["reason"] == "exclusive_with:A"
    p1 = {"id": "P1", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}
    p2 = {"id": "P2", "type": "fixed_discount", "target": {"sku": "shirt"}, "amount": 200}
    t = trace(cart, p1, p2)            # both give 200 on the single unit, no group: only one can take the unit
    assert [x["rule"] for x in t["applied"]] == ["P1"]
    assert rej(t)["P2"] == {"rule": "P2", "reason": "tie_break_lost", "detail": "equal_total=1800"}


def test_stackable_that_breaks_threshold_is_worse_total():
    s = {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True}
    t_ = {"id": "T", "type": "order_threshold", "min_spend": 4800, "amount": 500}
    t = trace(CART, s, t_)
    assert [a["rule"] for a in t["applied"]] == ["T"]
    assert rej(t)["S"] == {"rule": "S", "reason": "worse_total", "detail": "best_total_with_rule=4600"}


def test_rule_with_no_beneficial_application():
    b = {"id": "D", "type": "bundle_price", "items": [{"sku": "shirt", "qty": 1}, {"sku": "cap", "qty": 1}], "price": 3000}
    t = trace(CART, b)
    assert rej(t)["D"]["reason"] == "no_beneficial_application"


def test_capped_search_never_claims_worse_total():
    cart = mk_cart([L("shirt", 2000, 6), L("cap", 1000, 3)])
    t = trace(cart, X, Y, max_evaluations=2)
    assert t["optimal"] is False
    assert all(r["reason"] != "worse_total" for r in t["rejected"])
    assert rej(t)  # something was rejected with the search-limit reason
    assert {r["reason"] for r in t["rejected"]} <= {"not_selected_search_limit"}


def test_every_rule_appears_exactly_once_and_savings_add_up():
    cart = mk_cart([L("shirt", 2000, 3), L("cap", 1000, 2), L("sock", 300, 4, "acc")],
                   {"customer_id": "c", "visits_this_month": 3})
    raw = [X, Y, {"id": "A", "type": "percentage_discount", "target": {"category": "acc"}, "percent": 25},
           {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True},
           {"id": "O", "type": "order_threshold", "min_spend": 3000, "percent": 5},
           {"id": "N", "type": "nth_visit", "n": 3, "amount": 100},
           {"id": "M", "type": "nth_visit", "n": 9, "amount": 100}]
    t = trace(cart, *raw)
    ids = [a["rule"] for a in t["applied"]] + [r["rule"] for r in t["rejected"]]
    assert sorted(ids) == sorted(r["id"] for r in raw)
    assert sum(a["saving"] for a in t["applied"]) == t["final_discount"] == t["subtotal"] - t["final_total"]


def test_trace_is_deterministic_and_json_serialisable():
    cart = mk_cart([L("shirt", 2000, 2), L("cap", 1000, 2)])
    first = json.dumps(trace(cart, X, Y, version="v1"), sort_keys=True)
    assert all(json.dumps(trace(cart, X, Y, version="v1"), sort_keys=True) == first for _ in range(100))
    assert json.loads(first)["version"] == "v1"


def test_version_defaults_to_none():
    assert trace(CART, X)["version"] is None
