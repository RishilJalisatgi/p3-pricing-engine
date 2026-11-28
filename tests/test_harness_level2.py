"""Unit tests for the L2-C6 harness helpers (no server needed)."""
from harness._common import ONCE_RULES, catalogue_cart, catalogue_rules, once_cart, percentile
from harness.load_test import RateLimiter


def test_percentile_nearest_rank():
    values = list(range(1, 101))                       # 1..100
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile(values, 99) == 99
    assert percentile([], 95) == 0.0
    assert percentile([7.0], 95) == 7.0


def test_scenario_shapes_match_the_dod():
    rules = catalogue_rules()
    assert len(rules) == 500 and len({r["id"] for r in rules}) == 500
    cart = catalogue_cart()
    assert len(cart["lines"]) == 30
    # variant 1 must price differently from variant 0 (mid-load publish is observable)
    from app.engine.models import Cart
    from app.engine.quote import price_cart
    from app.engine.rules import parse_rules
    c = Cart.model_validate(cart)
    assert price_cart(c, parse_rules(catalogue_rules(0)))["final_total"] != \
        price_cart(c, parse_rules(catalogue_rules(1)))["final_total"]


def test_once_scenario_prices_with_the_offer():
    from app.engine.models import Cart
    from app.engine.quote import price_cart
    from app.engine.rules import parse_rules
    q = price_cart(Cart.model_validate(once_cart("cust-x")), parse_rules(ONCE_RULES))
    assert q["final_total"] == 1600 and [a["rule"] for a in q["applied"]] == ["O1"]


def test_rate_limiter_spaces_slots():
    import time
    limiter = RateLimiter(200.0)                       # 5 ms slots
    t0 = time.perf_counter()
    for _ in range(5):
        limiter.wait()
    assert time.perf_counter() - t0 >= 0.015           # 4 gaps of ~5 ms, with slack
