"""Candidate generation for non-stackable (unit-consuming) rules.

Units on one cart line are interchangeable, so a candidate says "N units of line L"
(a Part) and concrete unit ids (shirt#1, ...) are assigned later in evaluate.py.

generate_instances(rule, cart, remaining) is STATE-DEPENDENT: `remaining` is the
number of still-unconsumed units per line, so the same rule can be applied
repeatedly (e.g. buy 2 get 1 on 6 shirts) and never re-uses a consumed unit.
Output order is deterministic.
"""
from dataclasses import dataclass
from typing import Iterator

from .models import Cart
from .money import split_proportional
from .rules import BundlePrice, BuyXGetY, is_unit_consuming


@dataclass(frozen=True)
class Part:
    line: int     # index into cart.lines
    n: int        # units taken from that line
    saving: int   # minor units of discount attributed to those n units


@dataclass(frozen=True)
class Instance:
    """One application of a rule: which units it consumes and what it saves."""
    rule_id: str
    parts: tuple[Part, ...]

    @property
    def saving(self) -> int:
        return sum(p.saving for p in self.parts)

    def need(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for p in self.parts:
            out[p.line] = out.get(p.line, 0) + p.n
        return out

    def sort_key(self):
        return (-self.saving, tuple((p.line, p.n, p.saving) for p in self.parts))


def _compositions(lines: list[int], avail: list[int], k: int) -> Iterator[tuple[tuple[int, int], ...]]:
    """All ways to take exactly k units from `lines` (counts <= avail), deterministic order."""
    def rec(pos: int, left: int, chosen: tuple):
        if left == 0:
            yield chosen
            return
        if pos == len(lines):
            return
        line = lines[pos]
        for n in range(min(avail[line], left), -1, -1):
            yield from rec(pos + 1, left - n, chosen + (((line, n),) if n else ()))
    yield from rec(0, k, ())


def _per_unit(rule, cart: Cart, remaining) -> list[Instance]:
    out = []
    for i, line in enumerate(cart.lines):
        if remaining[i] > 0 and rule.target.matches(line):
            s = rule.discount(line.unit_price)
            if s > 0:
                out.append(Instance(rule.id, (Part(i, 1, s),)))
    return out


def _buy_x_get_y(rule: BuyXGetY, cart: Cart, remaining) -> list[Instance]:
    """Free units = the cheapest remaining `get.qty` units in the get pool.
    Buy units = any `buy.qty` other remaining units in the buy pool (all choices enumerated)."""
    avail = list(remaining)
    get_lines = sorted(
        (i for i, ln in enumerate(cart.lines) if rule.get.matches(ln)),
        key=lambda i: (cart.lines[i].unit_price, i),
    )
    need, get_parts = rule.get.qty, []
    for i in get_lines:
        if need == 0:
            break
        n = min(avail[i], need)
        if n:
            get_parts.append(Part(i, n, cart.lines[i].unit_price * n))
            avail[i] -= n
            need -= n
    if need or sum(p.saving for p in get_parts) == 0:
        return []
    buy_lines = [i for i, ln in enumerate(cart.lines) if rule.buy.matches(ln) and avail[i] > 0]
    return [
        Instance(rule.id, tuple(Part(i, n, 0) for i, n in combo) + tuple(get_parts))
        for combo in _compositions(buy_lines, avail, rule.buy.qty)
    ]


def _bundle(rule: BundlePrice, cart: Cart, remaining) -> list[Instance]:
    """One bundle = rule.items units sold for rule.price. Only beneficial bundles are emitted.
    The saving is spread over the bundle's lines by largest remainder (sums exactly)."""
    found: dict[tuple, Instance] = {}

    def rec(idx: int, avail: list[int], taken: tuple):
        if idx == len(rule.items):
            merged: dict[int, int] = {}
            for i, n in taken:
                merged[i] = merged.get(i, 0) + n
            key = tuple(sorted(merged.items()))
            if key in found:
                return
            gross = sum(cart.lines[i].unit_price * n for i, n in key)
            saving = gross - rule.price
            if saving > 0:
                shares = split_proportional(saving, [cart.lines[i].unit_price * n for i, n in key])
                found[key] = Instance(rule.id, tuple(Part(i, n, s) for (i, n), s in zip(key, shares)))
            return
        item = rule.items[idx]
        lines = [i for i, ln in enumerate(cart.lines) if item.matches(ln) and avail[i] > 0]
        for combo in _compositions(lines, avail, item.qty):
            nxt = list(avail)
            for i, n in combo:
                nxt[i] -= n
            rec(idx + 1, nxt, taken + combo)

    rec(0, list(remaining), ())
    return list(found.values())


def generate_instances(rule, cart: Cart, remaining) -> list[Instance]:
    """Candidate applications of a unit-consuming rule given still-free units."""
    if not is_unit_consuming(rule):
        return []
    if isinstance(rule, BuyXGetY):
        out = _buy_x_get_y(rule, cart, remaining)
    elif isinstance(rule, BundlePrice):
        out = _bundle(rule, cart, remaining)
    else:  # percentage_discount, fixed_discount, nth_visit/once_per_30_days with a target
        out = _per_unit(rule, cart, remaining)
    return sorted(out, key=Instance.sort_key)
