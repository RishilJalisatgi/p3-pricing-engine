"""Rule simulation (Level 3 / C2): "what would these past orders have cost under this draft?"

Pure and read-only: no FastAPI, no database. Each historical cart is priced under the draft
rules with the same exact optimizer the live path uses (`optimize_fast`), so a simulated total
is always the total `price_cart` would return for that cart and rule list. The explanation trace
is skipped on purpose: it re-searches every rejected rule, is not needed to compare totals, and is
by far the most expensive part of a full quote, so a simulation stays cheap next to live traffic.

Comparison is against a *baseline* the caller supplies per order (normally what was actually
quoted: its total and applied rule ids). Orders without a baseline are priced but excluded from the
baseline/delta totals so that `total_delta == draft_total - baseline_total` always holds.

Everything is deterministic: outcomes keep the input order, rule lists are sorted, and the
"largest changes" ranking breaks ties by order id.
"""
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from .fast_optimizer import optimize_fast
from .index import PreparedRules
from .models import Cart
from .optimizer import DEFAULT_MAX_EVALUATIONS


@dataclass(frozen=True)
class SimOrder:
    """One historical order to re-price. Baseline fields are optional."""
    order_id: str
    cart: Cart
    baseline_total: Optional[int] = None
    baseline_rules: Optional[tuple[str, ...]] = None   # rule ids applied in the baseline


@dataclass(frozen=True)
class OrderOutcome:
    order_id: str
    subtotal: int
    draft_total: int
    draft_rules: tuple[str, ...]            # distinct applied rule ids, sorted
    optimal: bool                           # False only if the evaluation cap stopped the search
    baseline_total: Optional[int] = None
    delta: Optional[int] = None             # draft_total - baseline_total (negative = cheaper)
    baseline_rules: Optional[tuple[str, ...]] = None
    rules_gained: tuple[str, ...] = ()      # applied under the draft, not in the baseline
    rules_lost: tuple[str, ...] = ()        # applied in the baseline, not under the draft

    def as_dict(self) -> dict:
        out = {"order_id": self.order_id, "subtotal": self.subtotal, "draft_total": self.draft_total,
               "draft_rules": list(self.draft_rules), "optimal": self.optimal}
        if self.baseline_total is not None:
            out.update(baseline_total=self.baseline_total, delta=self.delta)
        if self.baseline_rules is not None:
            out.update(baseline_rules=list(self.baseline_rules), rules_gained=list(self.rules_gained),
                       rules_lost=list(self.rules_lost))
        return out


@dataclass(frozen=True)
class SimulationSummary:
    orders: int
    orders_compared: int                    # orders that had a baseline total
    orders_changed: int                     # compared orders whose total differs
    orders_cheaper: int                     # draft total lower (customers pay less)
    orders_costlier: int                    # draft total higher
    baseline_total: int                     # sums over compared orders only
    draft_total: int
    total_delta: int                        # draft_total - baseline_total
    orders_not_optimal: int                 # evaluation cap hit: result is a best-effort bound
    orders_with_baseline_rules: int         # orders whose baseline rule ids were supplied
    # (rule id, orders using it under the draft [all orders], orders using it in the baseline
    #  [only orders with baseline rules]), sorted by id. The two counts are comparable only when
    #  orders_with_baseline_rules == orders.
    rule_usage: tuple[tuple[str, int, int], ...]

    def as_dict(self) -> dict:
        return {
            "orders": self.orders, "orders_compared": self.orders_compared,
            "orders_changed": self.orders_changed, "orders_cheaper": self.orders_cheaper,
            "orders_costlier": self.orders_costlier, "baseline_total": self.baseline_total,
            "draft_total": self.draft_total, "total_delta": self.total_delta,
            "orders_not_optimal": self.orders_not_optimal,
            "rule_usage": [self._usage(r, d, b) for r, d, b in self.rule_usage],
        }

    def _usage(self, rule: str, draft: int, base: int) -> dict:
        if self.orders_with_baseline_rules == 0:
            return {"rule": rule, "draft_orders": draft}
        out = {"rule": rule, "draft_orders": draft, "baseline_orders": base}
        if self.orders_with_baseline_rules == self.orders:
            out["change"] = draft - base
        return out


@dataclass(frozen=True)
class SimulationResult:
    outcomes: tuple[OrderOutcome, ...]
    summary: SimulationSummary

    def largest_changes(self, n: int = 10) -> tuple[OrderOutcome, ...]:
        """Compared orders with the biggest |delta| first (ties: lower order id); unchanged excluded."""
        moved = [o for o in self.outcomes if o.delta]
        moved.sort(key=lambda o: (-abs(o.delta), o.order_id))
        return tuple(moved[:max(n, 0)])


def simulate(orders: Iterable[SimOrder], rules: Sequence,
             max_evaluations: int = DEFAULT_MAX_EVALUATIONS,
             prepared: Optional[PreparedRules] = None) -> SimulationResult:
    """Price every order under `rules` and summarise against the baselines.

    `rules` are parsed rule objects (e.g. `parse_rules(draft_json)`). `prepared` may be a
    `PreparedRules` built for exactly these rule objects; it is built here when omitted, once
    for the whole batch.
    """
    rules = tuple(rules)
    if prepared is None or not prepared.matches(rules):
        prepared = PreparedRules(rules)

    outcomes: list[OrderOutcome] = []
    for o in orders:
        res = optimize_fast(o.cart, rules, max_evaluations, prepared=prepared)
        priced = res.priced
        draft_rules = tuple(sorted({a.rule_id for a in priced.applied}))
        base_rules = None if o.baseline_rules is None else tuple(sorted(set(o.baseline_rules)))
        gained = lost = ()
        if base_rules is not None:
            gained = tuple(sorted(set(draft_rules) - set(base_rules)))
            lost = tuple(sorted(set(base_rules) - set(draft_rules)))
        outcomes.append(OrderOutcome(
            order_id=o.order_id, subtotal=priced.subtotal, draft_total=priced.total,
            draft_rules=draft_rules, optimal=res.optimal,
            baseline_total=o.baseline_total,
            delta=None if o.baseline_total is None else priced.total - o.baseline_total,
            baseline_rules=base_rules, rules_gained=gained, rules_lost=lost,
        ))
    return SimulationResult(tuple(outcomes), _summarise(outcomes))


def _summarise(outcomes: Sequence[OrderOutcome]) -> SimulationSummary:
    compared = [o for o in outcomes if o.baseline_total is not None]
    usage: dict[str, list[int]] = {}
    for o in outcomes:
        for r in o.draft_rules:
            usage.setdefault(r, [0, 0])[0] += 1
        for r in o.baseline_rules or ():
            usage.setdefault(r, [0, 0])[1] += 1
    base_sum = sum(o.baseline_total for o in compared)
    draft_sum = sum(o.draft_total for o in compared)
    return SimulationSummary(
        orders=len(outcomes),
        orders_compared=len(compared),
        orders_changed=sum(1 for o in compared if o.delta),
        orders_cheaper=sum(1 for o in compared if o.delta and o.delta < 0),
        orders_costlier=sum(1 for o in compared if o.delta and o.delta > 0),
        baseline_total=base_sum,
        draft_total=draft_sum,
        total_delta=draft_sum - base_sum,
        orders_not_optimal=sum(1 for o in outcomes if not o.optimal),
        orders_with_baseline_rules=sum(1 for o in outcomes if o.baseline_rules is not None),
        rule_usage=tuple((r, d, b) for r, (d, b) in sorted(usage.items())),
    )
