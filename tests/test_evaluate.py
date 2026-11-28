from app.engine.evaluate import price_selection
from app.engine.promotions import generate_instances
from app.engine.selection import start
from tests.helpers import L, mk_cart, rules_of, select

X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
CART = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])


def inst(rule, cart, rem):
    return generate_instances(rule, cart, rem)[0]


def test_spec_greedy_example_y_beats_x():
    rs, m = rules_of(X, Y)
    s0 = start(CART)
    only_x = select(CART, m, ("inst", "X", inst(m["X"], CART, s0.remaining)))
    px = price_selection(CART, m, only_x)
    assert px.total == 4000 and px.discount == 1000
    s = select(CART, m, ("inst", "Y", inst(m["Y"], CART, s0.remaining)))
    s = select(CART, m, ("inst", "Y", inst(m["Y"], CART, s0.remaining)), ("inst", "Y", inst(m["Y"], CART, (1, 1))))
    py = price_selection(CART, m, s)
    assert py.total == 3400 and py.discount == 1600
    assert py.applied[0].rule_id == "Y" and py.applied[0].units == ("shirt#1", "shirt#2") and py.applied[0].saving == 1600


def test_free_unit_and_units_in_trace():
    rs, m = rules_of(X)
    p = price_selection(CART, m, select(CART, m, ("inst", "X", inst(m["X"], CART, (2, 1)))))
    assert p.total == 4000 and p.applied[0].units == ("shirt#1", "shirt#2", "cap#1")
    assert p.line_net == (4000, 0)


def test_bundle_pricing_total():
    rs, m = rules_of({"id": "d", "type": "bundle_price", "items": [{"sku": "shirt", "qty": 1}, {"sku": "cap", "qty": 1}], "price": 2500})
    p = price_selection(CART, m, select(CART, m, ("inst", "d", inst(m["d"], CART, (2, 1)))))
    assert p.total == 5000 - 500 and p.discount == 500


def test_stackable_applies_on_remaining_price_after_consuming_rule():
    rs, m = rules_of(
        Y, {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True},
    )
    s = select(CART, m, ("inst", "Y", inst(m["Y"], CART, (2, 1))), ("flag", "S"))
    p = price_selection(CART, m, s)
    # shirt#1: 2000-800=1200, then 10% of 1200 = 120 ; shirt#2 full 2000 then 10% = 200
    assert p.discount == 800 + 120 + 200 and p.total == 5000 - 1120
    assert {a.rule_id: a.saving for a in p.applied} == {"Y": 800, "S": 320}


def test_order_percent_and_fixed_cap():
    rs, m = rules_of({"id": "O", "type": "order_threshold", "min_spend": 1000, "percent": 10},
                     {"id": "F", "type": "order_threshold", "min_spend": 0, "amount": 99999})
    p = price_selection(CART, m, select(CART, m, ("flag", "O")))
    assert p.total == 4500 and p.order_discount == 500
    p2 = price_selection(CART, m, select(CART, m, ("flag", "F")))
    assert p2.total == 0                              # fixed capped at running total


def test_order_rules_run_in_priority_then_id_order_on_running_total():
    rs, m = rules_of({"id": "A", "type": "order_threshold", "min_spend": 0, "percent": 10, "priority": 1},
                     {"id": "B", "type": "order_threshold", "min_spend": 0, "amount": 1000, "priority": 5})
    p = price_selection(CART, m, select(CART, m, ("flag", "A"), ("flag", "B")))
    # B first: 5000-1000=4000, then 10% of 4000=400
    assert [a.rule_id for a in p.applied] == ["B", "A"] and p.total == 3600


def test_threshold_uses_post_item_discount_subtotal():
    rs, m = rules_of(Y, {"id": "T", "type": "order_threshold", "min_spend": 4500, "amount": 500})
    cart = CART
    s = select(cart, m, ("inst", "Y", inst(m["Y"], cart, (2, 1))), ("inst", "Y", inst(m["Y"], cart, (1, 1))), ("flag", "T"))
    p = price_selection(cart, m, s)       # subtotal 5000 >= 4500 but after Y it is 3400 < 4500
    assert p.total == 3400 and [(k.rule_id, k.reason) for k in p.skipped] == [("T", "threshold_not_met")]
    p2 = price_selection(cart, m, select(cart, m, ("flag", "T")))
    assert p2.total == 4500 and not p2.skipped


def test_gated_order_level_reward():
    rs, m = rules_of({"id": "n", "type": "nth_visit", "n": 1, "percent": 10})
    p = price_selection(CART, m, select(CART, m, ("flag", "n")))
    assert p.total == 4500 and p.applied[0].kind == "order"


def test_zero_effect_rule_is_skipped_not_applied():
    cart = mk_cart([L("shirt", 0)])
    rs, m = rules_of({"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "stackable": True})
    p = price_selection(cart, m, select(cart, m, ("flag", "S")))
    assert p.total == 0 and p.applied == () and p.skipped[0].reason == "no_effect"


def test_empty_selection_prices_at_subtotal():
    rs, m = rules_of(X)
    p = price_selection(CART, m, start(CART))
    assert p.total == p.subtotal == 5000 and p.discount == 0 and p.applied == ()


def test_invariants_and_determinism_over_many_runs():
    rs, m = rules_of(Y, {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 7, "stackable": True},
                     {"id": "O", "type": "order_threshold", "min_spend": 100, "percent": 3})
    results = set()
    for _ in range(200):
        s = select(CART, m, ("inst", "Y", inst(m["Y"], CART, (2, 1))), ("flag", "S"), ("flag", "O"))
        p = price_selection(CART, m, s)
        assert p.total == p.subtotal - sum(a.saving for a in p.applied) == sum(p.line_net) - p.order_discount
        results.add(p)
    assert len(results) == 1


def test_odd_bundle_saving_per_unit_split_is_exact():
    cart = mk_cart([L("a", 1000, 3)])
    rs, m = rules_of({"id": "d", "type": "bundle_price", "items": [{"sku": "a", "qty": 3}], "price": 2000})
    p = price_selection(cart, m, select(cart, m, ("inst", "d", inst(m["d"], cart, (3,)))))
    assert p.total == 2000 and p.line_net == (2000,)
