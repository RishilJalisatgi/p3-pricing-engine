"""Price a cart N times and require byte-identical output (total AND trace).

Usage (from the project root):
  python -m harness.check_determinism                  # G21, G35, G40 x 1000 runs
  python -m harness.check_determinism --cart G10 --runs 500
  python -m harness.check_determinism --all --runs 100
Exit code 0 = deterministic, 1 = mismatch.
"""
import argparse
import json
import sys

from app.engine.models import Cart
from app.engine.quote import price_cart
from app.engine.rules import parse_rules
from harness._common import load_golden

DEFAULT_CARTS = ["G21", "G35", "G40"]


def check(case: dict, runs: int) -> bool:
    cart, rules = Cart.model_validate(case["cart"]), parse_rules(case["rules"])
    first = json.dumps(price_cart(cart, rules, version=1), sort_keys=True)
    return all(json.dumps(price_cart(cart, rules, version=1), sort_keys=True) == first for _ in range(runs - 1))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1000)
    ap.add_argument("--cart", action="append", help="golden cart id (repeatable)")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args(argv)
    cases = load_golden()
    wanted = None if args.all else (args.cart or DEFAULT_CARTS)
    cases = [c for c in cases if wanted is None or c["id"] in wanted]
    bad = [c["id"] for c in cases if not check(c, args.runs)]
    for c in cases:
        print(f"{c['id']}: {'FAIL' if c['id'] in bad else 'ok'} ({args.runs} runs)")
    print("DETERMINISM " + ("FAILED: " + ",".join(bad) if bad else "OK"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
