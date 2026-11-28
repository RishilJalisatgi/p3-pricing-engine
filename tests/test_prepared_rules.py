"""Prepared rule descriptors (perf pass): reuse must never change results.

PreparedRules is built once per immutable rule list (e.g. a published rule-set
version) and reused by every quote. These tests prove the prepared path is
identical to building descriptors per quote, and that a mismatched prepared
object is ignored rather than trusted.
"""
import json
import pathlib
import random

import pytest

from app.engine.fast_optimizer import optimize_fast
from app.engine.index import PreparedRules, RuleIndex
from app.engine.models import Cart
from app.engine.optimizer import optimize
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from tests.test_optimizer_fast import random_case

GOLDEN_DIR = pathlib.Path(__file__).parent / "golden"
CASES = [c for f in sorted(GOLDEN_DIR.glob("golden_*.json")) for c in json.loads(f.read_text())]


@pytest.mark.parametrize("seed", range(40))
def test_prepared_index_matches_unprepared(seed):
    cart, rules = random_case(random.Random(5000 + seed))
    prepared = PreparedRules(rules)
    a, b = RuleIndex.build(cart, rules), RuleIndex.build(cart, rules, prepared)
    assert [r.id for r in b.eligible] == [r.id for r in a.eligible]
    assert b.rejections == a.rejections
    assert b.matching_lines == a.matching_lines
    assert b.max_consuming_saving == a.max_consuming_saving


@pytest.mark.parametrize("seed", range(40))
def test_prepared_optimize_and_price_match_unprepared(seed):
    cart, rules = random_case(random.Random(6000 + seed))
    prepared = PreparedRules(rules)
    a, b = optimize_fast(cart, rules), optimize_fast(cart, rules, prepared=prepared)
    assert b.selection == a.selection and b.priced == a.priced
    assert price_cart(cart, rules, prepared=prepared) == price_cart(cart, rules)
    oracle = optimize(cart, rules)                     # and still the oracle's answer
    assert b.selection == oracle.selection and b.priced == oracle.priced


def test_mismatched_prepared_is_ignored():
    cart, rules = random_case(random.Random(7000))
    _cart2, other_rules = random_case(random.Random(7001))
    foreign = PreparedRules(other_rules)
    a, b = RuleIndex.build(cart, rules), RuleIndex.build(cart, rules, foreign)
    assert [r.id for r in b.eligible] == [r.id for r in a.eligible]
    assert b.rejections == a.rejections


@pytest.mark.parametrize("case", CASES[:10], ids=[c["id"] for c in CASES[:10]])
def test_prepared_golden_subset(case):
    cart, rules = Cart.model_validate(case["cart"]), parse_rules(case["rules"])
    assert price_cart(cart, rules, prepared=PreparedRules(rules)) == price_cart(cart, rules)


def test_compiled_rule_set_carries_prepared_descriptors():
    from app.rulesets import CompiledRuleSet, StoredRuleSet, checksum_of, dump_rules
    raw = [{"id": "P", "type": "percentage_discount", "target": {"sku": "s0"}, "percent": 10},
           {"id": "O1", "type": "once_per_30_days", "percent": 20, "target": {"sku": "s0"}}]
    dumped = dump_rules(parse_rules(raw))
    compiled = CompiledRuleSet.from_stored(StoredRuleSet(3, dumped, checksum_of(dumped), None, None))
    assert compiled.has_once_rules is True
    assert compiled.prepared is not None and compiled.prepared.matches(compiled.rules)
    from tests.helpers import L, mk_cart
    cart = mk_cart([L("s0", 2000)], {"customer_id": "c"})
    assert price_cart(cart, compiled.rules, prepared=compiled.prepared) == \
        price_cart(cart, compiled.rules)
