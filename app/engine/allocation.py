"""Exact allocation of order-level discounts across cart lines (C3).

Each order-level rule's saving is split over the lines in proportion to what each
line still costs at that point (line_net minus allocations of earlier order rules),
using money.split_proportional (largest remainder, ties to the LAST line).
Parts therefore sum exactly to the rule's saving, and no line is pushed below 0.
Example: 1000 over three 1000-lines -> 333 / 333 / 334.

Per-line payable = line_net - order allocations. A full-line return refunds that
payable amount (e.g. 1000 - 334 = 666 for the line that carried 334).
"""
from dataclasses import dataclass

from .evaluate import Priced
from .models import Cart
from .money import split_proportional


@dataclass(frozen=True)
class Allocation:
    per_rule: tuple[tuple[str, tuple[int, ...]], ...]  # (order rule id, amount per line), application order
    order_discount: tuple[int, ...]                     # total order-level discount per line
    payable: tuple[int, ...]                            # amount the customer pays per line (= refund if returned)
    line_discount: tuple[int, ...]                      # item-level + order-level discount per line


def allocate(cart: Cart, priced: Priced) -> Allocation:
    remaining = list(priced.line_net)
    per_rule = []
    for a in priced.applied:
        if a.kind != "order":
            continue
        parts = split_proportional(a.saving, remaining)
        remaining = [r - p for r, p in zip(remaining, parts)]
        per_rule.append((a.rule_id, tuple(parts)))
    order_per_line = tuple(n - r for n, r in zip(priced.line_net, remaining))
    payable = tuple(remaining)
    line_discount = tuple(ln.unit_price * ln.qty - p for ln, p in zip(cart.lines, payable))
    assert sum(order_per_line) == priced.order_discount
    assert sum(payable) == priced.total and sum(line_discount) == priced.discount
    return Allocation(tuple(per_rule), order_per_line, payable, line_discount)
