from app.engine.models import Cart
from app.engine.rules import parse_rules
from app.engine.selection import add_flag, add_instance, start

NOW = "2026-11-28T10:00:00Z"


def mk_cart(lines, customer=None, priced_at=NOW):
    d = {"lines": lines, "priced_at": priced_at}
    if customer is not None:
        d["customer"] = customer
    return Cart.model_validate(d)


def L(sku, price, qty=1, category=None, line_id=None):
    d = {"sku": sku, "unit_price": price, "qty": qty}
    if category:
        d["category"] = category
    if line_id:
        d["line_id"] = line_id
    return d


def rules_of(*raw):
    rs = parse_rules(list(raw))
    return rs, {r.id: r for r in rs}


def select(cart, rmap, *steps):
    """steps: ('inst', rule_id, instance) or ('flag', rule_id)."""
    sel = start(cart)
    for s in steps:
        sel = add_instance(sel, rmap[s[1]], s[2]) if s[0] == "inst" else add_flag(sel, rmap[s[1]])
    return sel
