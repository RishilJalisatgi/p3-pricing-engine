import json

from app.engine.models import Cart
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from harness import check_determinism, check_sums
from harness._common import load_golden


def _case(cid):
    return next(c for c in load_golden() if c["id"] == cid)


def test_same_cart_priced_1000_times_gives_identical_total_and_trace():
    c = _case("G35")                      # stackable + order-level + item discount
    cart, rules = Cart.model_validate(c["cart"]), parse_rules(c["rules"])
    first = json.dumps(price_cart(cart, rules, version=12), sort_keys=True)
    for _ in range(999):
        assert json.dumps(price_cart(cart, rules, version=12), sort_keys=True) == first


def test_rule_input_order_does_not_change_the_result():
    c = _case("G40")
    cart = Cart.model_validate(c["cart"])
    base = price_cart(cart, parse_rules(c["rules"]))
    for perm in ([2, 1, 0], [1, 0, 2], [0, 2, 1]):
        rules = parse_rules([c["rules"][i] for i in perm])
        assert price_cart(cart, rules) == base


def test_harness_scripts_pass(capsys):
    assert check_determinism.main(["--runs", "50"]) == 0
    assert check_sums.main(["--random", "100"]) == 0
    out = capsys.readouterr().out
    assert "DETERMINISM OK" in out and "SUMS OK" in out


def test_harness_detects_a_broken_quote():
    c = _case("G35")
    q = price_cart(Cart.model_validate(c["cart"]), parse_rules(c["rules"]))
    assert check_sums.violations(q) == []
    q["lines"][0]["payable"] += 1
    assert check_sums.violations(q)
