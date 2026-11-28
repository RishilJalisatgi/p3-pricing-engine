"""Price a given Selection (the oracle the Stage 02 optimizer will call).

Phases, always in this order:
  1. unit-consuming instances, in selection order  (concrete units = lowest free index)
  2. stackable unit-level rules, sorted by (-priority, id), on each unit's remaining price
  3. order-level rules, sorted by (-priority, id), on the running total;
     OrderThreshold needs the subtotal AFTER phases 1-2 to be >= min_spend.
Discounts never take a price below zero. Everything is integer minor units.
"""
from dataclasses import dataclass
from typing import Mapping

from .models import Cart
from .money import split_proportional
from .rules import OrderThreshold, is_order_level, is_stackable_unit
from .selection import Selection


@dataclass(frozen=True)
class AppliedRule:
    rule_id: str
    kind: str                 # "unit" | "stackable" | "order"
    saving: int
    units: tuple[str, ...]    # affected/consumed unit ids; empty for order-level


@dataclass(frozen=True)
class Skipped:
    rule_id: str
    reason: str               # "threshold_not_met" | "no_effect"


@dataclass(frozen=True)
class Priced:
    subtotal: int
    total: int
    discount: int
    order_discount: int
    line_net: tuple[int, ...]  # per-line amount after unit-level phases (before order-level)
    applied: tuple[AppliedRule, ...]
    skipped: tuple[Skipped, ...]


def _sort_key(rule):
    return (-rule.priority, rule.id)


def price_selection(cart: Cart, rules: Mapping[str, object], sel: Selection) -> Priced:
    cur = [[ln.unit_price] * ln.qty for ln in cart.lines]
    next_free = [0] * len(cart.lines)
    unit_applied: dict[str, list] = {}   # rule id -> [saving, [unit ids]] (insertion ordered)

    # Phase 1: consuming instances
    for inst in sel.instances:
        entry = unit_applied.setdefault(inst.rule_id, [0, []])
        for part in inst.parts:
            base = next_free[part.line]
            # attribute the part's saving to its units in proportion to their current price
            # (a single unit trivially takes the whole saving - skip the general split)
            shares = (part.saving,) if part.n == 1 else \
                split_proportional(part.saving, cur[part.line][base:base + part.n])
            for k in range(part.n):
                idx = next_free[part.line] + k
                cur[part.line][idx] -= shares[k]
                assert cur[part.line][idx] >= 0, "unit price went negative"
                entry[1].append(cart.unit_id(part.line, idx))
            next_free[part.line] += part.n
        entry[0] += inst.saving
    applied = [AppliedRule(rid, "unit", s, tuple(u)) for rid, (s, u) in unit_applied.items()]
    skipped: list[Skipped] = []

    # Phase 2: stackable unit-level rules
    flagged = sorted((rules[r] for r in sel.flags), key=_sort_key)
    for rule in (r for r in flagged if is_stackable_unit(r)):
        saving, units = 0, []
        for i, ln in enumerate(cart.lines):
            if not rule.target.matches(ln):
                continue
            for k, price in enumerate(cur[i]):
                d = rule.discount(price)
                if d:
                    cur[i][k] -= d
                    saving += d
                    units.append(cart.unit_id(i, k))
        if saving:
            applied.append(AppliedRule(rule.id, "stackable", saving, tuple(units)))
        else:
            skipped.append(Skipped(rule.id, "no_effect"))

    line_net = tuple(sum(units) for units in cur)
    after_units = sum(line_net)

    # Phase 3: order-level rules
    running = after_units
    for rule in (r for r in flagged if is_order_level(r)):
        if isinstance(rule, OrderThreshold) and after_units < rule.min_spend:
            skipped.append(Skipped(rule.id, "threshold_not_met"))
            continue
        d = rule.discount(running)
        if d:
            running -= d
            applied.append(AppliedRule(rule.id, "order", d, ()))
        else:
            skipped.append(Skipped(rule.id, "no_effect"))

    subtotal = cart.subtotal
    return Priced(
        subtotal=subtotal, total=running, discount=subtotal - running,
        order_discount=after_units - running, line_net=line_net,
        applied=tuple(applied), skipped=tuple(skipped),
    )
