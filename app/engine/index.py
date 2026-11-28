"""Rule index (Level 2 / C5, prepared descriptors added for the perf pass).

`RuleIndex` precomputes, once per (cart, rules): unit quantities per
sku/category, matching lines per rule, consuming rules per line, the best
saving any consuming rule could take from one unit of each line, the expanded
unit list and stackable unit matches - plus the static eligibility split.

`PreparedRules` holds the per-rule static descriptors (kind, gate, match keys)
that do not depend on the cart. Building it costs one isinstance pass over the
rules; a `CompiledRuleSet` builds it once per published version and every quote
then reuses it instead of redoing that classification per quote. Descriptors
derive only from the immutable rule objects, so reuse across quotes of the
same version cannot go stale or mix versions.

Eligibility decided through the index must be identical to
`eligibility.split_rules`; the differential tests prove it on random carts,
for both the prepared and unprepared paths.
"""
from dataclasses import dataclass
from datetime import timedelta
from typing import Sequence

from .eligibility import Rejection
from .models import Cart
from .rules import (
    BundlePrice, BuyXGetY, NthVisit, OncePer30Days, OrderThreshold,
    is_order_level, is_stackable_unit, is_unit_consuming,
)


def _match_key(match) -> tuple[str, str]:
    return ("sku", match.sku) if match.sku is not None else ("category", match.category)


_IRRELEVANT_REASON = {"perunit": "no_matching_items", "bxgy": "not_enough_matching_units",
                      "bundle": "bundle_items_missing"}


class PreparedEntry:
    """One rule's cart-independent descriptor (plain slots class: built in bulk)."""

    __slots__ = ("rule", "kind", "gate", "target_key", "buy_key", "get_key", "item_keys",
                 "buy_qty", "get_qty", "min_spend", "n", "window_days", "keys", "irrelevant_rejection")

    def __init__(self, rule, kind, gate, target_key, buy_key=None, get_key=None,
                 item_keys=(), buy_qty=0, get_qty=0, min_spend=0, n=0, window_days=0):
        self.rule = rule
        self.kind = kind                # "perunit" | "bxgy" | "bundle" | "order"
        self.gate = gate                # None | "threshold" | "nth" | "once"
        self.target_key = target_key
        self.buy_key = buy_key
        self.get_key = get_key
        self.item_keys = item_keys      # bundle items: ((key, qty), ...)
        self.buy_qty = buy_qty
        self.get_qty = get_qty
        self.min_spend = min_spend
        self.n = n
        self.window_days = window_days
        if kind == "bxgy":              # all match keys whose lines this rule can touch
            self.keys = (buy_key, get_key)
        elif kind == "bundle":
            self.keys = tuple(k for k, _q in item_keys)
        else:
            self.keys = (target_key,) if target_key is not None else ()
        # Rejection used when the cart cannot touch this rule at all (immutable, so shared
        # across quotes instead of being allocated ~500x per quote).
        reason = _IRRELEVANT_REASON.get(kind)
        self.irrelevant_rejection = Rejection(rule.id, "ineligible", reason) if reason else None


class PreparedRules:
    """Cart-independent descriptors for one immutable rule list (see module docstring)."""

    def __init__(self, rules: Sequence):
        self.rules = tuple(rules)
        entries = []
        for r in self.rules:
            target = getattr(r, "target", None)
            target_key = _match_key(target) if target is not None else None
            if isinstance(r, BuyXGetY):
                entries.append(PreparedEntry(r, "bxgy", None, None,
                                             _match_key(r.buy), _match_key(r.get), (),
                                             r.buy.qty, r.get.qty))
            elif isinstance(r, BundlePrice):
                entries.append(PreparedEntry(r, "bundle", None, None, None, None,
                                             tuple((_match_key(it), it.qty) for it in r.items)))
            elif isinstance(r, OrderThreshold):
                entries.append(PreparedEntry(r, "order", "threshold", None, min_spend=r.min_spend))
            elif isinstance(r, (NthVisit, OncePer30Days)):
                gate = "nth" if isinstance(r, NthVisit) else "once"
                kind = "order" if target is None else "perunit"
                entries.append(PreparedEntry(r, kind, gate, target_key,
                                             n=getattr(r, "n", 0),
                                             window_days=getattr(r, "window_days", 0)))
            else:  # percentage_discount / fixed_discount (always targeted)
                entries.append(PreparedEntry(r, "perunit", None, target_key))
        self.entries = tuple(entries)
        self.by_id = {e.rule.id: e for e in self.entries}
        self.sorted_by_id = tuple(sorted(self.rules, key=lambda r: r.id))
        by_key: dict[tuple, list] = {}
        always = []
        for e in self.entries:
            if not e.keys:
                always.append(e)
            for k in e.keys:
                by_key.setdefault(k, []).append(e)
        self.by_key = {k: tuple(v) for k, v in by_key.items()}
        self.always = tuple(always)

    def relevant_entries(self, qty_by_key: dict) -> frozenset:
        """Entries that can touch a cart with these sku/category quantities,
        plus entries with no match keys (order-level / gated rules)."""
        out = set(self.always)
        for k in qty_by_key:
            out.update(self.by_key.get(k, ()))
        return frozenset(out)

    def __eq__(self, other):
        return isinstance(other, PreparedRules) and self.rules == other.rules

    def matches(self, rules: Sequence) -> bool:
        """True when `rules` is exactly the rule list this was prepared from."""
        rules = tuple(rules)
        return len(rules) == len(self.rules) and all(a is b for a, b in zip(rules, self.rules))


@dataclass(frozen=True)
class RuleIndex:
    cart: Cart
    rules: tuple
    by_id: dict
    eligible: tuple                      # rules that pass static eligibility, input order
    rejections: tuple                    # tuple[Rejection, ...], input order
    matching_lines: dict                 # rule id -> tuple[int, ...] lines the rule can touch (union)
    consuming: tuple                     # eligible unit-consuming rules, sorted (-priority, id)
    flags: tuple                         # eligible stackable/order rules, sorted (-priority, id)
    consuming_by_line: dict              # line index -> tuple of consuming rule ids touching it
    max_consuming_saving: tuple          # per line: best saving one consuming application could take per unit
    units: tuple                         # expanded units: (line index, price)
    stackable_units: dict                # stackable rule id -> tuple of unit positions it matches

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, cart: Cart, rules: Sequence, prepared: PreparedRules | None = None) -> "RuleIndex":
        rules = tuple(rules)
        if prepared is None or not prepared.matches(rules):
            prepared = PreparedRules(rules)
        by_id = {r.id: r for r in rules}

        lines_by_key: dict[tuple, list[int]] = {}
        qty_by_key: dict[tuple, int] = {}
        for i, ln in enumerate(cart.lines):
            for key in (("sku", ln.sku), ("category", ln.category)):
                if key[0] == "category" and ln.category is None:
                    continue
                lines_by_key.setdefault(key, []).append(i)
                qty_by_key[key] = qty_by_key.get(key, 0) + ln.qty
        lines_tuple = {k: tuple(v) for k, v in lines_by_key.items()}

        def union_qty(keys) -> int:
            seen: set[int] = set()
            for k in keys:
                seen.update(lines_tuple.get(k, ()))
            return sum(cart.lines[i].qty for i in seen)

        matching: dict[str, tuple[int, ...]] = {}
        eligible, rejections = [], []
        relevant = prepared.relevant_entries(qty_by_key)
        for e in prepared.entries:
            r = e.rule
            if e not in relevant:
                # Cannot touch this cart; the rejection reason follows from the
                # kind alone (same reason _check would reach first).
                matching[r.id] = ()
                rejections.append(e.irrelevant_rejection)
                continue
            keys = e.keys
            if not keys:
                lines = ()
            elif len(keys) == 1:
                lines = lines_tuple.get(keys[0], ())
            else:
                seen: set[int] = set()
                for k in keys:
                    seen.update(lines_tuple.get(k, ()))
                lines = tuple(sorted(seen))
            matching[r.id] = lines
            if e.kind == "perunit" and e.gate is None:
                # the common case (percentage/fixed): only the target check applies
                rej = (Rejection(r.id, "ineligible", "no_matching_items")
                       if qty_by_key.get(e.target_key, 0) == 0 else None)
            else:
                rej = _check(e, cart, qty_by_key, union_qty)
            (rejections if rej else eligible).append(rej or r)

        consuming = tuple(sorted((r for r in eligible if is_unit_consuming(r)),
                                 key=lambda r: (-r.priority, r.id)))
        flags = tuple(sorted((r for r in eligible if is_stackable_unit(r) or is_order_level(r)),
                             key=lambda r: (-r.priority, r.id)))

        by_line: dict[int, list[str]] = {i: [] for i in range(len(cart.lines))}
        for r in consuming:
            for i in matching[r.id]:
                by_line[i].append(r.id)

        get_lines = {e.rule.id: set(lines_tuple.get(e.get_key, ()))
                     for e in prepared.entries if e.kind == "bxgy"}
        max_saving = []
        for i, ln in enumerate(cart.lines):
            best = 0
            for rid in by_line[i]:
                e = prepared.by_id[rid]
                if e.kind == "perunit":
                    s = e.rule.discount(ln.unit_price)
                    if s > best:
                        best = s
                elif e.kind == "bxgy":
                    if i in get_lines[rid] and ln.unit_price > best:
                        best = ln.unit_price
                elif ln.unit_price > best:   # bundle: optimistic, up to the unit's price
                    best = ln.unit_price
            max_saving.append(best)

        units = tuple((i, ln.unit_price) for i, ln in enumerate(cart.lines) for _ in range(ln.qty))
        stackable_units = {}
        for r in flags:
            if is_stackable_unit(r):
                ls = set(matching[r.id])
                stackable_units[r.id] = tuple(p for p, (i, _p) in enumerate(units) if i in ls)
        return cls(
            cart=cart, rules=rules, by_id=by_id,
            eligible=tuple(eligible), rejections=tuple(rejections),
            matching_lines=matching, consuming=consuming, flags=flags,
            consuming_by_line={i: tuple(v) for i, v in by_line.items()},
            max_consuming_saving=tuple(max_saving),
            units=units, stackable_units=stackable_units,
        )

    # -------------------------------------------------------------- relevance
    def relevant_consuming(self, remaining) -> list:
        """Eligible consuming rules that can still take a unit (some matching line has units free).

        BXGY/bundle rules are kept whenever any line they touch is free; their own
        generator decides whether a full application is still possible.
        """
        return [r for r in self.consuming
                if any(remaining[i] > 0 for i in self.matching_lines[r.id])]


def _check(e: PreparedEntry, cart: Cart, qty_by_key: dict, union_qty) -> Rejection | None:
    """Eligibility via indexed quantities; mirrors eligibility.check_eligibility exactly."""
    rid = e.rule.id

    if e.target_key is not None and qty_by_key.get(e.target_key, 0) == 0:
        return Rejection(rid, "ineligible", "no_matching_items")

    if e.kind == "bxgy":
        if qty_by_key.get(e.buy_key, 0) < e.buy_qty or qty_by_key.get(e.get_key, 0) < e.get_qty:
            return Rejection(rid, "ineligible", "not_enough_matching_units")
        if union_qty(e.keys) < e.buy_qty + e.get_qty:
            return Rejection(rid, "ineligible", "not_enough_matching_units")
    elif e.kind == "bundle":
        if any(qty_by_key.get(k, 0) < q for k, q in e.item_keys):
            return Rejection(rid, "ineligible", "bundle_items_missing")
        if union_qty(e.keys) < sum(q for _k, q in e.item_keys):
            return Rejection(rid, "ineligible", "bundle_items_missing")
    elif e.gate == "threshold":
        if cart.subtotal < e.min_spend:
            return Rejection(rid, "threshold_not_met",
                             f"subtotal_{cart.subtotal}_below_min_spend_{e.min_spend}")
    elif e.gate == "nth":
        cust = cart.customer
        if cust is None or cust.visits_this_month is None:
            return Rejection(rid, "ineligible", "visit_count_not_supplied")
        if cust.visits_this_month != e.n:
            return Rejection(rid, "ineligible", f"visit_{cust.visits_this_month}_is_not_visit_{e.n}")
    elif e.gate == "once":
        cust = cart.customer
        if cust is None or cust.customer_id is None:
            return Rejection(rid, "ineligible", "customer_not_identified")
        last = cust.redemptions.get(rid)
        if last is not None and cart.priced_at - last < timedelta(days=e.window_days):
            return Rejection(rid, "ineligible",
                             f"already_redeemed_{last.isoformat()}_within_{e.window_days}_days")
    return None
