"""Focused candidate-generation tests, one section per promotion type."""
from app.engine.promotions import generate_instances
from app.engine.selection import start
from tests.helpers import L, mk_cart, rules_of


def gen(raw, cart, remaining=None):
    rs, _ = rules_of(raw)
    rem = remaining if remaining is not None else start(cart).remaining
    return generate_instances(rs[0], cart, rem)


# 1. percentage_discount
def test_percentage_item_and_remaining_units():
    raw = {"id": "y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
    cart = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])
    inst = gen(raw, cart)
    assert len(inst) == 1 and inst[0].saving == 800 and inst[0].need() == {0: 1}
    assert gen(raw, cart, (0, 1)) == []            # consumed units are not offered


def test_percentage_category_and_rounding():
    raw = {"id": "c", "type": "percentage_discount", "target": {"category": "tops"}, "percent": 10}
    cart = mk_cart([L("a", 125, 1, "tops"), L("b", 999, 1, "tops"), L("c", 500, 1, "shoes")])
    assert sorted(i.saving for i in gen(raw, cart)) == [13, 100]   # 12.5->13, 99.9->100


# 2. fixed_discount
def test_fixed_is_capped_at_unit_price():
    raw = {"id": "f", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 700}
    inst = gen(raw, mk_cart([L("cap", 500, 1), L("cap2", 900, 1, line_id="x")]))
    assert [i.saving for i in inst] == [500]


# 3. buy_x_get_y
BX = {"id": "x", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}


def test_bxgy_spec_example():
    inst = gen(BX, mk_cart([L("shirt", 2000, 2), L("cap", 1000)]))
    assert len(inst) == 1 and inst[0].saving == 1000 and inst[0].need() == {0: 2, 1: 1}


def test_bxgy_cheapest_eligible_is_free():
    cart = mk_cart([L("shirt", 2000, 2), L("cap", 1500, 1, line_id="capA"), L("cap", 1000, 1, line_id="capB")])
    raw = {**BX, "get": {"sku": "cap", "qty": 1}}
    inst = gen(raw, cart)
    assert [i.saving for i in inst] == [1000]


def test_bxgy_shared_pool_cheapest_of_group_free():
    raw = {"id": "s", "type": "buy_x_get_y", "buy": {"category": "t", "qty": 2}, "get": {"category": "t", "qty": 1}}
    cart = mk_cart([L("a", 2000, 2, "t"), L("b", 1000, 1, "t")])
    inst = gen(raw, cart)
    assert inst and all(i.saving == 1000 for i in inst)
    assert all(sum(i.need().values()) == 3 for i in inst)


def test_bxgy_repeats_until_units_run_out_and_needs_full_group():
    cart = mk_cart([L("shirt", 2000, 4), L("cap", 1000, 2)])
    first = gen(BX, cart)[0]
    rem = tuple(r - first.need().get(i, 0) for i, r in enumerate((4, 2)))
    assert rem == (2, 1) and len(gen(BX, cart, rem)) == 1
    assert gen(BX, cart, (1, 1)) == [] and gen(BX, cart, (2, 0)) == []


def test_bxgy_free_unit_priced_zero_gives_no_instance():
    assert gen(BX, mk_cart([L("shirt", 2000, 2), L("cap", 0, 1)])) == []


# 4. bundle_price
BUNDLE = {"id": "d", "type": "bundle_price", "items": [{"sku": "shirt", "qty": 1}, {"sku": "cap", "qty": 1}], "price": 2500}


def test_bundle_saving_and_repeat():
    cart = mk_cart([L("shirt", 2000, 2), L("cap", 1000, 2)])
    inst = gen(BUNDLE, cart)
    assert len(inst) == 1 and inst[0].saving == 500 and inst[0].need() == {0: 1, 1: 1}
    assert len(gen(BUNDLE, cart, (1, 1))) == 1 and gen(BUNDLE, cart, (1, 0)) == []


def test_bundle_not_beneficial_emits_nothing():
    assert gen({**BUNDLE, "price": 3000}, mk_cart([L("shirt", 2000), L("cap", 1000)])) == []
    assert gen({**BUNDLE, "price": 3500}, mk_cart([L("shirt", 2000), L("cap", 1000)])) == []


def test_bundle_saving_spread_sums_exactly():
    raw = {**BUNDLE, "price": 2998}
    inst = gen(raw, mk_cart([L("shirt", 2000), L("cap", 1000)]))[0]
    assert inst.saving == 2 and sum(p.saving for p in inst.parts) == 2


def test_bundle_category_choices_enumerated():
    raw = {"id": "d", "type": "bundle_price", "items": [{"category": "t", "qty": 2}], "price": 2500}
    cart = mk_cart([L("a", 1000, 1, "t"), L("b", 2000, 1, "t"), L("c", 3000, 1, "t")])
    assert sorted(i.saving for i in gen(raw, cart)) == [500, 1500, 2500]  # a+b, a+c, b+c -> 3000,4000,5000 minus 2500


# 5. order_threshold -> evaluated in test_evaluate.py (order-level: generates no unit instances)
def test_order_level_rules_generate_no_unit_instances():
    cart = mk_cart([L("a", 5000)], {"customer_id": "c", "visits_this_month": 1})
    assert gen({"id": "o", "type": "order_threshold", "min_spend": 1, "percent": 10}, cart) == []
    assert gen({"id": "n", "type": "nth_visit", "n": 1, "percent": 10}, cart) == []
    assert gen({"id": "t", "type": "once_per_30_days", "percent": 10}, cart) == []


# 6/7. nth_visit and once_per_30_days with an item target behave as unit rewards
def test_gated_rules_with_target_generate_unit_instances():
    cart = mk_cart([L("shirt", 2000, 2)], {"customer_id": "c", "visits_this_month": 3})
    n = gen({"id": "n", "type": "nth_visit", "n": 3, "percent": 25, "target": {"sku": "shirt"}}, cart)
    o = gen({"id": "o", "type": "once_per_30_days", "amount": 300, "target": {"sku": "shirt"}}, cart)
    assert n[0].saving == 500 and o[0].saving == 300


def test_stackable_rules_generate_no_instances():
    raw = {"id": "s", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 10, "stackable": True}
    assert gen(raw, mk_cart([L("a", 1000)])) == []


def test_generation_is_deterministic():
    cart = mk_cart([L("a", 1000, 1, "t"), L("b", 1000, 1, "t"), L("c", 1000, 2, "t")])
    raw = {"id": "d", "type": "bundle_price", "items": [{"category": "t", "qty": 2}], "price": 1500}
    assert all(gen(raw, cart) == gen(raw, cart) for _ in range(20))
