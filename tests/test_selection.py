import pytest

from app.engine.promotions import generate_instances
from app.engine.selection import add_flag, add_instance, check_flag, check_instance, start
from tests.helpers import L, mk_cart, rules_of

CART = mk_cart([L("shirt", 2000, 2), L("cap", 1000)])
PQ = [
    {"id": "P", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10, "exclusivity_group": "g"},
    {"id": "Q", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 15, "exclusivity_group": "g"},
]


def first(rule, sel):
    return generate_instances(rule, CART, sel.remaining)[0]


def test_unit_can_be_consumed_only_once():
    rs, m = rules_of(
        {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
        {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40},
    )
    sel = add_instance(start(CART), m["X"], first(m["X"], start(CART)))
    assert sel.remaining == (0, 0)
    y = generate_instances(m["Y"], CART, start(CART).remaining)[0]
    assert check_instance(sel, m["Y"], y) == "unit_already_consumed"
    with pytest.raises(ValueError, match="unit_already_consumed"):
        add_instance(sel, m["Y"], y)


def test_same_rule_applied_repeatedly_until_exhausted():
    rs, m = rules_of({"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40})
    sel = start(CART)
    for _ in range(2):
        sel = add_instance(sel, m["Y"], first(m["Y"], sel))
    assert sel.remaining == (0, 1)
    y = generate_instances(m["Y"], CART, (2, 1))[0]
    assert check_instance(sel, m["Y"], y) == "unit_already_consumed"


def test_exclusivity_group_blocks_other_rule_but_not_itself():
    rs, m = rules_of(*PQ)
    sel = add_instance(start(CART), m["P"], first(m["P"], start(CART)))
    assert dict(sel.groups) == {"g": "P"}
    q = first(m["Q"], sel)
    assert check_instance(sel, m["Q"], q) == "exclusive_with:P"
    assert check_instance(sel, m["P"], first(m["P"], sel)) is None   # same rule again is fine


def test_different_or_no_group_do_not_conflict():
    rs, m = rules_of(
        {**PQ[0]}, {**PQ[1], "exclusivity_group": "h"},
        {"id": "N", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100},
    )
    sel = add_instance(start(CART), m["P"], first(m["P"], start(CART)))
    assert check_instance(sel, m["Q"], first(m["Q"], sel)) is None
    assert check_instance(sel, m["N"], first(m["N"], sel)) is None


def test_stackable_and_order_rules_consume_nothing_but_obey_groups():
    rs, m = rules_of(
        {"id": "S", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 5, "stackable": True, "exclusivity_group": "g"},
        {"id": "O", "type": "order_threshold", "min_spend": 1, "percent": 5, "exclusivity_group": "g"},
        {"id": "O2", "type": "order_threshold", "min_spend": 1, "percent": 5},
        PQ[0],
    )
    sel = add_flag(start(CART), m["S"])
    assert sel.remaining == (2, 1)
    assert check_flag(sel, m["O"]) == "exclusive_with:S"
    assert check_flag(sel, m["O2"]) is None
    assert check_flag(sel, m["S"]) == "already_selected"
    assert check_instance(sel, m["P"], first(m["P"], sel)) == "exclusive_with:S"


def test_wrong_kind_is_invalid():
    rs, m = rules_of(PQ[0], {"id": "O", "type": "order_threshold", "min_spend": 1, "percent": 5})
    inst = first(m["P"], start(CART))
    assert check_instance(start(CART), m["O"], inst) == "invalid_instance"
    assert check_flag(start(CART), m["P"]) == "invalid_instance"


def test_selection_is_immutable():
    rs, m = rules_of(PQ[0])
    s0 = start(CART)
    add_instance(s0, m["P"], first(m["P"], s0))
    assert s0.remaining == (2, 1) and s0.instances == ()
