"""Invariant checker: line-level discounts add up EXACTLY to the total discount.

Checks every golden cart plus N seeded random carts (rules include order-level and stackable ones):
  sum(line discount) == total discount, sum(payable) == final total,
  per order rule: sum(allocation) == that rule's saving, no negative payable.

Usage (project root):  python -m harness.check_sums [--random 500] [--seed 1]
Exit code 0 = all invariants hold, 1 = violation.
"""
import argparse
import random
import sys

from app.engine.models import Cart
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from harness._common import load_golden


def violations(q: dict) -> list[str]:
    out = []
    if sum(l["discount"] for l in q["lines"]) != q["final_discount"]:
        out.append("sum(line discount) != final_discount")
    if sum(l["payable"] for l in q["lines"]) != q["final_total"]:
        out.append("sum(payable) != final_total")
    if any(l["payable"] < 0 for l in q["lines"]):
        out.append("negative payable")
    savings = {a["rule"]: a["saving"] for a in q["applied"]}
    for alloc in q["order_allocations"]:
        if sum(alloc["by_line"].values()) != savings[alloc["rule"]]:
            out.append(f"allocation of {alloc['rule']} does not sum to its saving")
    if q["subtotal"] - q["final_discount"] != q["final_total"]:
        out.append("subtotal - discount != total")
    return out


def random_case(rnd: random.Random) -> tuple[dict, list[dict]]:
    lines = [{"sku": f"s{i}", "unit_price": rnd.randint(1, 900) * 7, "qty": rnd.randint(1, 3),
              "category": rnd.choice(["a", "b"])} for i in range(rnd.randint(1, 5))]
    rules = [
        {"id": "p", "type": "percentage_discount", "target": {"category": "a"},
         "percent": rnd.choice([10, 12.5, 33.33]), "stackable": rnd.random() < 0.5},
        {"id": "x", "type": "buy_x_get_y", "buy": {"category": "a", "qty": 2}, "get": {"category": "b", "qty": 1}},
        {"id": "o1", "type": "order_threshold", "min_spend": rnd.randint(0, 4000), "percent": rnd.choice([3, 7.5, 15])},
        {"id": "o2", "type": "order_threshold", "min_spend": 0, "amount": rnd.randint(1, 900), "priority": 2},
    ]
    return {"lines": lines, "priced_at": "2026-11-28T10:00:00Z"}, rules


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--random", type=int, default=500)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args(argv)
    problems, checked = [], 0
    for c in load_golden():
        q = price_cart(Cart.model_validate(c["cart"]), parse_rules(c["rules"]))
        checked += 1
        problems += [f"{c['id']}: {v}" for v in violations(q)]
    rnd = random.Random(args.seed)
    for n in range(args.random):
        cart, rules = random_case(rnd)
        q = price_cart(Cart.model_validate(cart), parse_rules(rules))
        checked += 1
        problems += [f"random#{n}: {v}" for v in violations(q)]
    print(f"checked {checked} quotes")
    print("SUMS " + ("FAILED\n" + "\n".join(problems) if problems else "OK"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
