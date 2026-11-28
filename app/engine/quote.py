"""One call that prices a cart: optimize + trace + allocation (no FastAPI)."""
from typing import Sequence

from .allocation import allocate
from .models import Cart
from .optimizer import DEFAULT_MAX_EVALUATIONS, optimize
from .trace import build_trace


def price_cart(cart: Cart, rules: Sequence, version=None, max_evaluations: int = DEFAULT_MAX_EVALUATIONS) -> dict:
    result = optimize(cart, rules, max_evaluations)
    trace = build_trace(cart, rules, result, version, max_evaluations)
    alloc = allocate(cart, result.priced)
    ids = [ln.line_id for ln in cart.lines]
    lines = [
        {
            "line_id": ids[i],
            "list_amount": ln.unit_price * ln.qty,
            "item_discount": ln.unit_price * ln.qty - result.priced.line_net[i],
            "order_discount": alloc.order_discount[i],
            "discount": alloc.line_discount[i],
            "payable": alloc.payable[i],
        }
        for i, ln in enumerate(cart.lines)
    ]
    order_allocations = [
        {"rule": rid, "by_line": {ids[i]: amt for i, amt in enumerate(parts)}} for rid, parts in alloc.per_rule
    ]
    return {**trace, "lines": lines, "order_allocations": order_allocations}
