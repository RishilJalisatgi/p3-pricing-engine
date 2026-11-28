"""Static eligibility: can this rule possibly apply to this cart / customer / time?

Dynamic checks (which units are still free, exclusivity) are in selection.py;
the post-discount spend threshold is evaluated in evaluate.py.
"""
from dataclasses import dataclass
from datetime import timedelta

from .models import Cart
from .rules import BundlePrice, BuyXGetY, FixedDiscount, NthVisit, OncePer30Days, OrderThreshold, PercentageDiscount


@dataclass(frozen=True)
class Rejection:
    rule_id: str
    reason: str  # "ineligible" | "threshold_not_met" (more reasons are added by the optimizer)
    detail: str = ""


def _qty(cart: Cart, match) -> int:
    return sum(ln.qty for ln in cart.lines if match.matches(ln))


def _union_qty(cart: Cart, matches) -> int:
    return sum(ln.qty for ln in cart.lines if any(m.matches(ln) for m in matches))


def check_eligibility(rule, cart: Cart) -> Rejection | None:
    """None if the rule may apply; otherwise a Rejection explaining why not."""
    def no(detail, reason="ineligible"):
        return Rejection(rule.id, reason, detail)

    target = getattr(rule, "target", None)
    if target is not None and _qty(cart, target) == 0:
        return no("no_matching_items")

    if isinstance(rule, BuyXGetY):
        if _qty(cart, rule.buy) < rule.buy.qty or _qty(cart, rule.get) < rule.get.qty:
            return no("not_enough_matching_units")
        if _union_qty(cart, [rule.buy, rule.get]) < rule.buy.qty + rule.get.qty:
            return no("not_enough_matching_units")
    elif isinstance(rule, BundlePrice):
        if any(_qty(cart, it) < it.qty for it in rule.items):
            return no("bundle_items_missing")
        if _union_qty(cart, rule.items) < sum(it.qty for it in rule.items):
            return no("bundle_items_missing")
    elif isinstance(rule, OrderThreshold):
        if cart.subtotal < rule.min_spend:
            return no(f"subtotal_{cart.subtotal}_below_min_spend_{rule.min_spend}", "threshold_not_met")
    elif isinstance(rule, NthVisit):
        cust = cart.customer
        if cust is None or cust.visits_this_month is None:
            return no("visit_count_not_supplied")
        if cust.visits_this_month != rule.n:
            return no(f"visit_{cust.visits_this_month}_is_not_visit_{rule.n}")
    elif isinstance(rule, OncePer30Days):
        cust = cart.customer
        if cust is None or cust.customer_id is None:
            return no("customer_not_identified")
        last = cust.redemptions.get(rule.id)
        # A redemption stamped in the future is treated as inside the window (conservative).
        if last is not None and cart.priced_at - last < timedelta(days=rule.window_days):
            return no(f"already_redeemed_{last.isoformat()}_within_{rule.window_days}_days")
    return None


def split_rules(cart: Cart, rules) -> tuple[list, list[Rejection]]:
    """Return (eligible rules, rejections), both in input order."""
    ok, rejected = [], []
    for r in rules:
        rej = check_eligibility(r, cart)
        (rejected if rej else ok).append(rej or r)
    return ok, rejected
