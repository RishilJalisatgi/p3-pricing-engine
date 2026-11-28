from app.engine.eligibility import check_eligibility, split_rules
from tests.helpers import L, mk_cart, rules_of

NTH = {"id": "n", "type": "nth_visit", "n": 3, "percent": 10}
ONCE = {"id": "o", "type": "once_per_30_days", "percent": 10}


def elig(raw, cart):
    rs, _ = rules_of(raw)
    return check_eligibility(rs[0], cart)


def test_nth_visit():
    base = [L("a", 1000)]
    assert elig(NTH, mk_cart(base, {"visits_this_month": 3})) is None
    r = elig(NTH, mk_cart(base, {"visits_this_month": 2}))
    assert r.reason == "ineligible" and "visit_2" in r.detail
    assert elig(NTH, mk_cart(base, {})).detail == "visit_count_not_supplied"
    assert elig(NTH, mk_cart(base)).detail == "visit_count_not_supplied"


def test_once_per_30_days_window_boundaries():
    base = [L("a", 1000)]
    cust = lambda ts: {"customer_id": "c1", "redemptions": {"o": ts} if ts else {}}
    assert elig(ONCE, mk_cart(base, cust(None))) is None
    assert elig(ONCE, mk_cart(base, cust("2026-10-29T10:00:00Z"))) is None          # exactly 30 days ago
    r = elig(ONCE, mk_cart(base, cust("2026-10-29T10:00:01Z")))                       # 29d 23h 59m 59s
    assert r and r.reason == "ineligible" and "already_redeemed" in r.detail
    assert elig(ONCE, mk_cart(base, cust("2026-12-01T00:00:00Z")))                    # future stamp: conservative
    assert elig(ONCE, mk_cart(base, cust("2026-09-01T00:00:00Z"))) is None
    assert elig(ONCE, mk_cart(base)).detail == "customer_not_identified"


def test_other_offer_redemption_does_not_block():
    c = mk_cart([L("a", 1)], {"customer_id": "c", "redemptions": {"other": "2026-11-27T00:00:00Z"}})
    assert elig(ONCE, c) is None


def test_threshold_static_check_uses_undiscounted_subtotal():
    rule = {"id": "t", "type": "order_threshold", "min_spend": 5000, "amount": 500}
    assert elig(rule, mk_cart([L("a", 5000)])) is None
    r = elig(rule, mk_cart([L("a", 4999)]))
    assert r.reason == "threshold_not_met"


def test_no_matching_items_and_insufficient_units():
    c = mk_cart([L("shirt", 2000, 1), L("cap", 1000)])
    pct = {"id": "p", "type": "percentage_discount", "target": {"sku": "hat"}, "percent": 10}
    assert elig(pct, c).detail == "no_matching_items"
    bx = {"id": "b", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
    assert elig(bx, c).detail == "not_enough_matching_units"
    bx_shared = {"id": "b", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "shirt", "qty": 1}}
    assert elig(bx_shared, mk_cart([L("shirt", 2000, 2)])).detail == "not_enough_matching_units"
    assert elig(bx_shared, mk_cart([L("shirt", 2000, 3)])) is None
    bundle = {"id": "d", "type": "bundle_price", "items": [{"sku": "shirt", "qty": 1}, {"sku": "hat", "qty": 1}], "price": 1}
    assert elig(bundle, c).detail == "bundle_items_missing"


def test_split_rules_preserves_order():
    rs, _ = rules_of(NTH, ONCE)
    ok, rej = split_rules(mk_cart([L("a", 1)], {"customer_id": "c", "visits_this_month": 1}), rs)
    assert [r.id for r in ok] == ["o"] and [r.rule_id for r in rej] == ["n"]
