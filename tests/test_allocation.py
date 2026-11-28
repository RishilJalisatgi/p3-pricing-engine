import json
import random

import pytest

from app.engine.allocation import allocate
from app.engine.optimizer import optimize
from app.engine.quote import price_cart
from tests.helpers import L, mk_cart, rules_of

ORDER_1000 = {"id": "O", "type": "order_threshold", "min_spend": 0, "amount": 1000}


def alloc_for(cart, *raw):
    rs, _ = rules_of(*raw)
    res = optimize(cart, rs)
    return res, allocate(cart, res.priced)


def test_spec_exact_spread_333_333_334():
    cart = mk_cart([L("a", 1000), L("b", 1000), L("c", 1000)])
    res, al = alloc_for(cart, ORDER_1000)
    assert al.order_discount == (333, 333, 334) and sum(al.order_discount) == 1000
    assert al.payable == (667, 667, 666) and sum(al.payable) == res.priced.total == 2000


def test_partial_return_refunds_line_payable_not_whole_discount():
    cart = mk_cart([L("a", 1000), L("b", 1000), L("c", 1000)])
    _, al = alloc_for(cart, ORDER_1000)
    assert al.payable[2] == 1000 - 334 == 666       # spec: refund 666, not 1000-1000
    assert al.payable[0] == 1000 - 333 == 667


def test_proportional_to_line_amounts():
    cart = mk_cart([L("a", 5000), L("b", 3000), L("c", 2000)])
    _, al = alloc_for(cart, ORDER_1000)
    assert al.order_discount == (500, 300, 200)


def test_uneven_weights_remainder_goes_to_largest_fraction_then_last():
    cart = mk_cart([L("a", 3333), L("b", 3333), L("c", 3334)])
    _, al = alloc_for(cart, {"id": "O", "type": "order_threshold", "min_spend": 0, "amount": 100})
    assert al.order_discount == (33, 33, 34)


def test_zero_net_line_gets_no_allocation():
    cart = mk_cart([L("free", 0), L("a", 1000), L("b", 1000)])
    _, al = alloc_for(cart, {"id": "O", "type": "order_threshold", "min_spend": 0, "amount": 101})
    assert al.order_discount[0] == 0 and sum(al.order_discount) == 101


def test_item_discount_reduces_the_weight_of_a_line():
    cart = mk_cart([L("shirt", 2000), L("cap", 2000)])
    y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}
    o = {"id": "O", "type": "order_threshold", "min_spend": 0, "amount": 300}
    res, al = alloc_for(cart, y, o)
    assert res.priced.line_net == (1000, 2000)
    assert al.order_discount == (100, 200)
    assert al.line_discount == (1000 + 100, 200) and sum(al.line_discount) == res.priced.discount


def test_no_order_rules_gives_zero_allocation():
    cart = mk_cart([L("a", 1000)])
    res, al = alloc_for(cart)
    assert al.order_discount == (0,) and al.per_rule == () and al.payable == (1000,)


def test_multiple_order_rules_allocated_sequentially_and_sum_exactly():
    cart = mk_cart([L("a", 1000), L("b", 1000), L("c", 1000)])
    o1 = {"id": "O1", "type": "order_threshold", "min_spend": 0, "amount": 1000, "priority": 5}
    o2 = {"id": "O2", "type": "order_threshold", "min_spend": 0, "percent": 10, "priority": 1}
    res, al = alloc_for(cart, o1, o2)
    assert [r for r, _ in al.per_rule] == ["O1", "O2"]
    savings = {a.rule_id: a.saving for a in res.priced.applied}
    for rid, parts in al.per_rule:
        assert sum(parts) == savings[rid]
    assert sum(al.order_discount) == res.priced.order_discount == 1000 + 200
    assert all(p >= 0 for p in al.payable)


@pytest.mark.parametrize("seed", range(100))
def test_line_discounts_always_sum_exactly_on_random_carts(seed):
    rnd = random.Random(seed)
    lines = [L(f"s{i}", rnd.randint(1, 500) * 7, rnd.randint(1, 3), rnd.choice(["a", "b"])) for i in range(rnd.randint(1, 4))]
    raw = [{"id": "p", "type": "percentage_discount", "target": {"category": "a"}, "percent": rnd.choice([10, 12.5, 33.33]),
            "stackable": rnd.random() < 0.5},
           {"id": "o1", "type": "order_threshold", "min_spend": rnd.randint(0, 3000), "percent": rnd.choice([3, 7.5, 15])},
           {"id": "o2", "type": "order_threshold", "min_spend": 0, "amount": rnd.randint(1, 900), "priority": 2}]
    cart = mk_cart(lines)
    rs, _ = rules_of(*raw)
    res = optimize(cart, rs)
    al = allocate(cart, res.priced)
    assert sum(al.line_discount) == res.priced.discount
    assert sum(al.payable) == res.priced.total
    assert sum(al.order_discount) == res.priced.order_discount
    assert all(p >= 0 for p in al.payable)
    assert all(ld <= ln.unit_price * ln.qty for ld, ln in zip(al.line_discount, cart.lines))


def test_price_cart_end_to_end_shape_and_determinism():
    cart = mk_cart([L("a", 1000), L("b", 1000), L("c", 1000)])
    rs, _ = rules_of(ORDER_1000)
    q = price_cart(cart, rs, version=7)
    assert q["version"] == 7 and q["final_total"] == 2000 and q["final_discount"] == 1000
    assert [l["order_discount"] for l in q["lines"]] == [333, 333, 334]
    assert sum(l["discount"] for l in q["lines"]) == q["final_discount"]
    assert sum(l["payable"] for l in q["lines"]) == q["final_total"]
    assert q["order_allocations"] == [{"rule": "O", "by_line": {"a": 333, "b": 333, "c": 334}}]
    first = json.dumps(q, sort_keys=True)
    assert all(json.dumps(price_cart(cart, rs, version=7), sort_keys=True) == first for _ in range(50))
