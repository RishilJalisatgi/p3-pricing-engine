"""Level 3: property-based tests for the exact-sum spread of order-level discounts.

Layer 1 - `split_proportional` (the primitive): parts sum EXACTLY to the total, are bounded by
their weights, deviate from the exact share by less than one minor unit, and ties go to the
last line. Checked against an independent `fractions.Fraction` reference.

Layer 2 - `price_cart` end to end (random carts + random item/order rules): every order rule's
per-line allocation sums exactly to its saving, line discounts sum exactly to the cart discount,
no line goes negative, and returning lines refunds exactly what they paid (partial returns).

Pure engine tests: no database, no HTTP.
"""
from fractions import Fraction

from hypothesis import HealthCheck, given, settings, strategies as st

from app.engine.models import Cart
from app.engine.money import split_proportional
from app.engine.quote import price_cart
from app.engine.rules import parse_rules

NOW = "2026-11-28T10:00:00Z"
SLOW = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


# ------------------------------------------------------------------ layer 1: split_proportional
@st.composite
def split_inputs(draw):
    weights = draw(st.lists(st.integers(0, 10**9), min_size=1, max_size=40))
    total = draw(st.integers(0, sum(weights)))
    return total, weights


def reference_split(total: int, weights: list[int]) -> list[int]:
    """Independent largest-remainder split using exact rationals (ties -> last index)."""
    if total == 0:
        return [0] * len(weights)
    w_sum = sum(weights)
    shares = [Fraction(total * w, w_sum) for w in weights]
    parts = [int(s) for s in shares]                       # floor (shares >= 0)
    order = sorted(range(len(weights)), key=lambda i: (-(shares[i] - parts[i]), -i))
    for i in order[: total - sum(parts)]:
        parts[i] += 1
    return parts


@settings(max_examples=500, deadline=None)
@given(split_inputs())
def test_split_sums_exactly_and_is_bounded(args):
    total, weights = args
    parts = split_proportional(total, weights)
    assert len(parts) == len(weights)
    assert sum(parts) == total                              # not a cent lost or invented
    assert all(0 <= p <= w for p, w in zip(parts, weights))  # never pushes a line below zero


@settings(max_examples=500, deadline=None)
@given(split_inputs())
def test_split_is_within_one_unit_of_the_exact_share(args):
    total, weights = args
    w_sum = sum(weights)
    for p, w in zip(split_proportional(total, weights), weights):
        exact = Fraction(total * w, w_sum) if w_sum else Fraction(0)
        assert abs(Fraction(p) - exact) < 1


@settings(max_examples=500, deadline=None)
@given(split_inputs())
def test_split_matches_independent_reference(args):
    total, weights = args
    assert split_proportional(total, weights) == reference_split(total, weights)


@settings(max_examples=300, deadline=None)
@given(split_inputs())
def test_split_is_deterministic_and_does_not_mutate_input(args):
    total, weights = args
    before = list(weights)
    assert split_proportional(total, weights) == split_proportional(total, weights)
    assert weights == before


@settings(max_examples=300, deadline=None)
@given(st.integers(1, 10**6), st.integers(1, 12), st.integers(1, 10**6))
def test_equal_weights_ties_go_to_the_last_lines(weight, n, total_seed):
    total = total_seed % (weight * n + 1)
    parts = split_proportional(total, [weight] * n)
    assert max(parts) - min(parts) <= 1
    assert parts == sorted(parts)                           # larger parts sit at the END
    assert split_proportional(1000, [1000, 1000, 1000]) == [333, 333, 334]  # the spec example


@settings(max_examples=300, deadline=None)
@given(split_inputs())
def test_zero_weight_lines_get_nothing(args):
    total, weights = args
    for p, w in zip(split_proportional(total, weights), weights):
        if w == 0:
            assert p == 0


# ------------------------------------------------------------------ layer 2: price_cart end to end
@st.composite
def carts(draw):
    n = draw(st.integers(1, 6))
    lines = [{"sku": f"s{i}", "category": draw(st.sampled_from(["a", "b"])),
              "unit_price": draw(st.integers(0, 20_000)), "qty": draw(st.integers(1, 3))}
             for i in range(n)]
    return Cart.model_validate({"lines": lines, "priced_at": NOW}), n


@st.composite
def rule_sets(draw, n_skus):
    raw = []
    for i in range(draw(st.integers(0, 3))):                # item-level rules shrink line weights
        raw.append({"id": f"I{i}", "type": "percentage_discount",
                    "target": {"sku": f"s{draw(st.integers(0, n_skus - 1))}"},
                    "percent": draw(st.integers(1, 90))})
    for i in range(draw(st.integers(1, 3))):                # order-level rules get spread
        rule = {"id": f"O{i}", "type": "order_threshold", "min_spend": draw(st.integers(0, 20_000))}
        if draw(st.booleans()):
            rule["percent"] = draw(st.integers(1, 100))
        else:
            rule["amount"] = draw(st.integers(1, 60_000))
        raw.append(rule)
    return parse_rules(raw)


@st.composite
def priced_case(draw):
    cart, n = draw(carts())
    rules = draw(rule_sets(n))
    return cart, price_cart(cart, rules)


@SLOW
@given(priced_case())
def test_every_order_rule_allocation_sums_exactly_to_its_saving(case):
    cart, res = case
    saving = {a["rule"]: a["saving"] for a in res["applied"]}
    ids = [ln.line_id for ln in cart.lines]
    for alloc in res["order_allocations"]:
        assert set(alloc["by_line"]) == set(ids)
        assert all(v >= 0 for v in alloc["by_line"].values())
        assert sum(alloc["by_line"].values()) == saving[alloc["rule"]]


@SLOW
@given(priced_case())
def test_line_amounts_sum_exactly_to_the_cart_totals(case):
    cart, res = case
    lines = res["lines"]
    assert sum(l["order_discount"] for l in lines) == sum(
        sum(a["by_line"].values()) for a in res["order_allocations"])
    assert sum(l["discount"] for l in lines) == res["final_discount"]
    assert sum(l["payable"] for l in lines) == res["final_total"]
    assert sum(l["list_amount"] for l in lines) == res["subtotal"]
    for l in lines:
        assert l["discount"] == l["item_discount"] + l["order_discount"]
        assert l["payable"] == l["list_amount"] - l["discount"]
        assert 0 <= l["payable"] <= l["list_amount"]        # no negative line, no markup


@SLOW
@given(priced_case(), st.data())
def test_partial_return_refunds_exactly_the_line_payable(case, data):
    cart, res = case
    lines = res["lines"]
    returned = data.draw(st.lists(st.sampled_from(range(len(lines))), unique=True))
    refund = sum(lines[i]["payable"] for i in returned)
    kept = sum(lines[i]["payable"] for i in range(len(lines)) if i not in returned)
    assert refund + kept == res["final_total"]              # refunds never exceed what was paid
    assert 0 <= refund <= res["final_total"]
    everything = sum(l["payable"] for l in lines)
    assert everything == res["final_total"]                 # returning all lines refunds the total


@SLOW
@given(carts(), st.data())
def test_pricing_is_deterministic_for_the_same_cart_and_rules(cart_n, data):
    cart, n = cart_n
    rules = data.draw(rule_sets(n))
    first = price_cart(cart, rules)
    assert price_cart(cart, rules) == first                 # whole quote, spread included
    assert price_cart(cart, list(reversed(rules))) == first              # input order is irrelevant
