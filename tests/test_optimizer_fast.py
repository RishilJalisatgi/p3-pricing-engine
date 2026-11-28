"""L2-C5 differential tests: the fast optimizer must agree with the Level 1 oracle.

Compared exactly: selection, priced result, optimal flag, eligible ids and
static rejections (and, via price_cart, the whole quote incl. trace and line
allocations). `evaluations`/`nodes` are allowed to differ - doing less work is
the point. Capped searches are only required to report `optimal is False`.
"""
import json
import pathlib
import random
import time

import pytest

from app.engine.eligibility import split_rules
from app.engine.fast_optimizer import generate_instances_indexed, optimize_fast
from app.engine.index import RuleIndex
from app.engine.models import Cart
from app.engine.optimizer import optimize
from app.engine.promotions import generate_instances
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from tests.helpers import L, mk_cart, rules_of

GOLDEN_DIR = pathlib.Path(__file__).parent / "golden"
CASES = [c for f in sorted(GOLDEN_DIR.glob("golden_*.json")) for c in json.loads(f.read_text())]


def assert_same_result(cart, rules, **kw):
    a, b = optimize(cart, rules, **kw), optimize_fast(cart, rules, **kw)
    assert (a is None) == (b is None)
    if a is None:
        return
    assert b.selection == a.selection
    assert b.priced == a.priced
    assert b.optimal == a.optimal
    assert b.eligible_ids == a.eligible_ids
    assert b.rejections == a.rejections


# ---------------------------------------------------------------- golden pack
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_fast_matches_oracle_on_all_40_golden_carts(case):
    cart, rules = Cart.model_validate(case["cart"]), parse_rules(case["rules"])
    assert price_cart(cart, rules, fast=True) == price_cart(cart, rules, fast=False)
    assert_same_result(cart, rules)


# ---------------------------------------------------------------- random carts
SKUS = ["s0", "s1", "s2", "s3"]
CATS = ["c0", "c1"]


def random_case(rnd: random.Random):
    lines = []
    for i in range(rnd.randint(1, 4)):
        lines.append(L(SKUS[i], rnd.randint(1, 30) * 100, rnd.randint(1, 3), CATS[i % 2]))
    customer = None
    if rnd.random() < 0.6:
        customer = {"customer_id": "cust", "visits_this_month": rnd.randint(1, 4)}
        if rnd.random() < 0.5:
            customer["redemptions"] = {"G1": "2026-11-25T00:00:00Z", "G2": "2026-09-01T00:00:00Z"}
    cart = mk_cart(lines, customer)
    raw = []
    for j in range(rnd.randint(1, 6)):
        rid = f"R{j}"
        kind = rnd.choice(["pct", "fixed", "bxgy", "bundle", "order", "nth", "once"])
        rule = {"id": rid, "priority": rnd.randint(-2, 3)}
        target = rnd.choice([{"sku": rnd.choice(SKUS)}, {"category": rnd.choice(CATS)}])
        reward = ({"percent": rnd.choice([5, 10, 25, 50])} if rnd.random() < 0.5
                  else {"amount": rnd.randint(1, 8) * 50})
        if kind == "pct":
            rule.update(type="percentage_discount", target=target, percent=rnd.choice([5, 10, 25, 50]))
        elif kind == "fixed":
            rule.update(type="fixed_discount", target=target, amount=rnd.randint(1, 8) * 50)
        elif kind == "bxgy":
            rule.update(type="buy_x_get_y",
                        buy={"sku": rnd.choice(SKUS), "qty": rnd.randint(1, 2)},
                        get={"sku": rnd.choice(SKUS), "qty": 1})
        elif kind == "bundle":
            rule.update(type="bundle_price",
                        items=[{"sku": SKUS[0], "qty": 1}, {"sku": SKUS[1], "qty": 1}],
                        price=rnd.randint(5, 45) * 100)
        elif kind == "order":
            rule.update(type="order_threshold", min_spend=rnd.randint(5, 40) * 100, **reward)
        elif kind == "nth":
            rule.update(type="nth_visit", n=rnd.randint(1, 4), **reward)
            if rnd.random() < 0.5:
                rule["target"] = target
        else:
            rule.update(type="once_per_30_days", **reward)
            if rnd.random() < 0.5:
                rule["target"] = target
            if rid in ("R0", "R1"):      # align with the redemptions used above sometimes
                rule["id"] = "G1" if rid == "R0" else "G2"
        if kind in ("pct", "fixed", "nth", "once") and "target" in rule and rnd.random() < 0.3:
            rule["stackable"] = True
        if rnd.random() < 0.35:
            rule["exclusivity_group"] = rnd.choice(["g", "h"])
        raw.append(rule)
    ids = [r["id"] for r in raw]
    if len(ids) != len(set(ids)):
        return random_case(rnd)
    rules, _ = rules_of(*raw)
    return cart, rules


@pytest.mark.parametrize("seed", range(120))
def test_fast_matches_oracle_on_random_carts(seed):
    cart, rules = random_case(random.Random(seed))
    assert_same_result(cart, rules)
    assert price_cart(cart, rules, fast=True) == price_cart(cart, rules, fast=False)


@pytest.mark.parametrize("seed", range(40))
def test_fast_matches_oracle_for_every_required_rule(seed):
    cart, rules = random_case(random.Random(1000 + seed))
    for r in rules:
        assert_same_result(cart, rules, require=r.id)


@pytest.mark.parametrize("seed", range(60))
def test_index_eligibility_matches_split_rules(seed):
    cart, rules = random_case(random.Random(2000 + seed))
    eligible, rejections = split_rules(cart, rules)
    index = RuleIndex.build(cart, rules)
    assert [r.id for r in index.eligible] == [r.id for r in eligible]
    assert list(index.rejections) == rejections


@pytest.mark.parametrize("seed", range(60))
def test_indexed_candidate_generation_matches_oracle(seed):
    rnd = random.Random(3000 + seed)
    cart, rules = random_case(rnd)
    index = RuleIndex.build(cart, rules)
    remaining = tuple(rnd.randint(0, ln.qty) for ln in cart.lines)
    for rule in index.consuming:
        assert generate_instances_indexed(rule, cart, index, remaining) == \
            generate_instances(rule, cart, remaining)


def test_fast_tie_break_winner_is_not_the_greedy_first_found():
    # Z on both units (one distinct rule) beats Z+A (two distinct rules) on the
    # priority-vector tie-break, but a per-unit greedy picks A (smaller id) on
    # line 2 first. Pruning equal-bound branches would lose the winner here.
    cart = mk_cart([L("s1", 1000, 1, "c"), L("s2", 1000, 1, "c")])
    rs, _ = rules_of(
        {"id": "Z", "type": "fixed_discount", "target": {"category": "c"}, "amount": 100},
        {"id": "A", "type": "fixed_discount", "target": {"sku": "s2"}, "amount": 100})
    assert_same_result(cart, rs)
    fast = optimize_fast(cart, rs)
    assert {a.rule_id for a in fast.priced.applied} == {"Z"} and fast.priced.total == 1800
    assert price_cart(cart, rs, fast=True) == price_cart(cart, rs, fast=False)


def test_fast_cap_reports_not_optimal():
    cart = mk_cart([L("shirt", 2000, 6), L("cap", 1000, 3)])
    rs, _ = rules_of(
        {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
        {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40})
    capped = optimize_fast(cart, rs, max_evaluations=3)
    assert not capped.optimal and capped.evaluations <= 3
    assert capped.priced.total >= optimize(cart, rs).priced.total


# ---------------------------------------------------------------- 500 rules
def catalogue_rules(n=500):
    raw = []
    for j in range(n):
        if j % 2:
            raw.append({"id": f"R{j}", "type": "percentage_discount",
                        "target": {"sku": f"s{j}"}, "percent": 10 + (j % 4) * 5})
        else:
            raw.append({"id": f"R{j}", "type": "fixed_discount",
                        "target": {"sku": f"s{j}"}, "amount": 100 + (j % 7) * 50})
    return raw


def test_500_rule_catalogue_30_line_cart_is_fast_and_exact():
    rnd = random.Random(11)
    lines = [L(f"s{i}", 1000 + rnd.randint(0, 40) * 50, 1, f"c{i % 6}") for i in range(30)]
    cart, (rules, _r) = mk_cart(lines), rules_of(*catalogue_rules())
    # Independent expectation: one rule per present SKU, no groups/flags, so
    # each unit simply gets its rule's discount.
    expected = sum(ln["unit_price"] - _r[f"R{i}"].discount(ln["unit_price"])
                   for i, ln in enumerate(lines))
    t0 = time.perf_counter()
    result = optimize_fast(cart, rules)
    elapsed = time.perf_counter() - t0
    assert result.optimal and result.priced.total == expected
    assert elapsed < 5.0                       # measured ~0.005s; generous bound
    t0 = time.perf_counter()
    q = price_cart(cart, rules)
    elapsed = time.perf_counter() - t0
    assert q["final_total"] == expected and q["optimal"] is True
    assert len(q["applied"]) + len(q["rejected"]) == 500
    assert elapsed < 5.0                       # measured ~0.003s; p95 work is C6


def test_dense_500_rules_sharing_30_skus_still_exact():
    rnd = random.Random(7)
    lines = [L(f"s{i}", 1000 + rnd.randint(0, 40) * 50, 1, f"c{i % 6}") for i in range(30)]
    raw = []
    for j in range(500):
        sku = f"s{rnd.randint(0, 59)}"
        if rnd.random() < 0.5:
            raw.append({"id": f"R{j}", "type": "percentage_discount",
                        "target": {"sku": sku}, "percent": rnd.choice([5, 10, 15, 20])})
        else:
            raw.append({"id": f"R{j}", "type": "fixed_discount",
                        "target": {"sku": sku}, "amount": rnd.randint(1, 10) * 50})
    cart, (rules, rmap) = mk_cart(lines), rules_of(*raw)
    # Independent expectation: plain per-unit rules only, so the optimum takes
    # the best discount available for each unit.
    expected = cart.subtotal - sum(
        max((rmap[f"R{j}"].discount(ln["unit_price"]) for j in range(500)
             if raw[j]["target"]["sku"] == ln["sku"]), default=0)
        for ln in lines)
    t0 = time.perf_counter()
    result = optimize_fast(cart, rules)
    assert result.optimal and result.priced.total == expected
    assert time.perf_counter() - t0 < 5.0      # measured ~0.01s


# ---------------------------------------------------------------- rule catalog
def test_compiled_rule_set_catalog_relevance():
    from app.rulesets import CompiledRuleSet, StoredRuleSet, checksum_of, dump_rules
    raw = catalogue_rules(20) + [{"id": "OT", "type": "order_threshold", "min_spend": 100, "percent": 5},
                                 {"id": "ABSENT", "type": "percentage_discount",
                                  "target": {"sku": "nope"}, "percent": 10}]
    dumped = dump_rules(parse_rules(raw))
    compiled = CompiledRuleSet.from_stored(
        StoredRuleSet(1, dumped, checksum_of(dumped), None, None))
    cart = mk_cart([L("s3", 1000), L("s4", 1000)])
    relevant = {r.id for r in compiled.relevant_rules(cart)}
    eligible, _ = split_rules(cart, compiled.rules)
    assert {r.id for r in eligible} <= relevant          # never filters out an eligible rule
    assert "ABSENT" not in relevant and "OT" in relevant
    assert {"R3", "R4"} <= relevant
