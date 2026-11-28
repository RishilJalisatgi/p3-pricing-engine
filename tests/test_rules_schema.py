from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.engine.rules import parse_rules

VALID = [
    {"id": "p", "type": "percentage_discount", "target": {"category": "shirts"}, "percent": 40},
    {"id": "f", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 500, "exclusivity_group": "g", "priority": 5},
    {"id": "b", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
    {"id": "d", "type": "bundle_price", "items": [{"sku": "a", "qty": 1}, {"category": "c", "qty": 2}], "price": 2500},
    {"id": "o", "type": "order_threshold", "min_spend": 5000, "percent": 10},
    {"id": "n", "type": "nth_visit", "n": 3, "percent": 15, "target": {"sku": "x"}},
    {"id": "t", "type": "once_per_30_days", "amount": 300},
]


def test_all_seven_types_parse():
    rules = parse_rules(VALID)
    assert [r.type for r in rules] == [
        "percentage_discount", "fixed_discount", "buy_x_get_y", "bundle_price",
        "order_threshold", "nth_visit", "once_per_30_days"]
    assert rules[6].window_days == 30 and rules[6].target is None
    assert rules[1].exclusivity_group == "g" and rules[1].priority == 5


def test_percent_parsed_as_decimal_from_json_float():
    r = parse_rules([{"id": "p", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 12.5}])[0]
    assert r.percent == Decimal("12.5") and r.discount(1000) == 125


def _bad(**over):
    base = {"id": "p", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 10}
    base.update(over)
    return [base]


@pytest.mark.parametrize("raw", [
    _bad(percent=0), _bad(percent=101), _bad(percent=12.345), _bad(percent=None),
    _bad(amount=5), _bad(id=""), _bad(target={}), _bad(target={"sku": "a", "category": "b"}),
    _bad(extra_field=1), _bad(type="nope"), _bad(priority=True), _bad(priority=5000),
    [{"id": "f", "type": "fixed_discount", "target": {"sku": "a"}, "amount": 5.5}],
    [{"id": "f", "type": "fixed_discount", "target": {"sku": "a"}, "amount": -5}],
    [{"id": "f", "type": "fixed_discount", "target": {"sku": "a"}, "amount": True}],
    [{"id": "f", "type": "fixed_discount", "target": {"sku": "a"}, "percent": 5}],
    [{"id": "b", "type": "buy_x_get_y", "buy": {"sku": "a", "qty": 0}, "get": {"sku": "b", "qty": 1}}],
    [{"id": "b", "type": "buy_x_get_y", "buy": {"sku": "a", "qty": 1}, "get": {"sku": "b", "qty": 1}, "stackable": True}],
    [{"id": "d", "type": "bundle_price", "items": [], "price": 1}],
    [{"id": "d", "type": "bundle_price", "items": [{"sku": "a", "qty": 1}], "price": 1, "stackable": True}],
    [{"id": "n", "type": "nth_visit", "n": 0, "percent": 5}],
    [{"id": "o", "type": "order_threshold", "percent": 5}],
])
def test_invalid_rules_rejected(raw):
    with pytest.raises((ValidationError, ValueError)):
        parse_rules(raw)


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        parse_rules(VALID[:1] + VALID[:1])
