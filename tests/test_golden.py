"""Golden cart pack: expected values are hand-computed (see each cart's `note`)."""
import json
import pathlib

import pytest

from app.engine.models import Cart
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from tests.greedy import greedy_total

GOLDEN_DIR = pathlib.Path(__file__).parent / "golden"
CASES = [c for f in sorted(GOLDEN_DIR.glob("golden_*.json")) for c in json.loads(f.read_text())]
EXPECTED_PACK_SIZE = 40


def test_pack_ids_unique_and_size():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) == EXPECTED_PACK_SIZE


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_golden_cart(case):
    cart = Cart.model_validate(case["cart"])
    rules = parse_rules(case["rules"])
    exp = case["expected"]
    q = price_cart(cart, rules)

    assert q["optimal"] is True
    assert q["final_total"] == exp["total"], case["note"]
    assert sorted(a["rule"] for a in q["applied"]) == exp["applied"]
    assert {r["rule"]: r["reason"] for r in q["rejected"]}.keys() == exp["rejected"].keys()
    for r in q["rejected"]:
        assert r["reason"].startswith(exp["rejected"][r["rule"]]), (r, case["note"])
    assert {r["id"] for r in case["rules"]} == {a["rule"] for a in q["applied"]} | {r["rule"] for r in q["rejected"]}

    # money invariants
    assert q["subtotal"] - q["final_discount"] == q["final_total"]
    assert sum(a["saving"] for a in q["applied"]) == q["final_discount"]
    assert sum(l["discount"] for l in q["lines"]) == q["final_discount"]
    assert sum(l["payable"] for l in q["lines"]) == q["final_total"]
    if "line_payable" in exp:
        assert [l["payable"] for l in q["lines"]] == exp["line_payable"]

    assert price_cart(cart, rules) == q   # deterministic


GREEDY_CASES = [c for c in CASES if "greedy_fails" in c["tags"]]


def test_at_least_eight_greedy_failure_carts():
    assert len(GREEDY_CASES) >= 8


@pytest.mark.parametrize("case", GREEDY_CASES, ids=[c["id"] for c in GREEDY_CASES])
@pytest.mark.parametrize("mode", ["saving", "input"])
def test_greedy_gives_a_worse_total_than_expected(case, mode):
    cart, rules = Cart.model_validate(case["cart"]), parse_rules(case["rules"])
    assert greedy_total(cart, rules, mode) > case["expected"]["total"], case["note"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_optimizer_never_worse_than_greedy(case):
    cart, rules = Cart.model_validate(case["cart"]), parse_rules(case["rules"])
    for mode in ("saving", "input"):
        assert case["expected"]["total"] <= greedy_total(cart, rules, mode)


def test_pack_covers_required_areas():
    tags = [t for c in CASES for t in c["tags"]]
    for required in ["percentage", "fixed", "buy_x_get_y", "bundle", "order_threshold", "nth_visit",
                     "once_per_30_days", "exclusivity", "item-usage", "stacking", "eligibility",
                     "order-level", "interaction", "tie_break"]:
        assert required in tags, required
    assert tags.count("tie_break") >= 3
