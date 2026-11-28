"""Faster exact optimizer (Level 2 / C5). Same optimum as `optimizer.optimize`, less work.

The Level 1 optimizer stays untouched as the correctness oracle. This module
returns the identical `OptimizeResult` selection (hence identical pricing and
trace) whenever the search is not cut short by `max_evaluations`:

  * a `RuleIndex` resolves eligibility and matching lines once, instead of
    scanning every rule against every line at every node;
  * candidate generation only touches lines a rule can match;
  * search is ordered best-saving-first and seeded with a greedy selection, so
    a strong incumbent is found early;
  * nodes are pruned with an admissible optimistic bound: the best saving any
    still-free unit could still get, plus every flag applied optimistically.
    The bound never overstates what a descendant can save, and nodes are only
    pruned when the bound is strictly worse than the incumbent, so equal-total
    tie-break candidates are never cut;
  * when every consuming rule is a per-unit rule (the common large-catalogue
    case) the search branches on one unit at a time (assign it to a rule or
    leave it) instead of enumerating applications in every order, which
    removes the subset/permutation explosion of the generic search.

Correctness argument: both searches enumerate the same legal selections
(permutations deduplicated / units assigned exactly once), price candidates
with the same `price_selection`, and keep the best under the same total-order
quality key, so an untruncated search returns the oracle's selection. The
differential tests in tests/test_optimizer_fast.py prove this empirically on
the golden pack, random carts of every rule type, and 500-rule carts.
"""
from typing import Sequence

from .evaluate import price_selection
from .index import PreparedRules, RuleIndex
from .models import Cart
from .optimizer import (
    DEFAULT_MAX_EVALUATIONS, OptimizeResult, _flag_subsets, _quality_key, canonical, inst_key,
)
from .promotions import Instance, Part, generate_instances
from .rules import BundlePrice, BuyXGetY, OrderThreshold, is_stackable_unit
from .selection import Selection, add_instance, check_instance, start


def generate_instances_indexed(rule, cart: Cart, index: RuleIndex, remaining) -> list[Instance]:
    """Same instances as promotions.generate_instances, via the index.

    BXGY / bundle enumeration is delegated unchanged; per-unit rules only look
    at lines they can match instead of every cart line.
    """
    if isinstance(rule, (BuyXGetY, BundlePrice)):
        return generate_instances(rule, cart, remaining)
    out = []
    for i in index.matching_lines[rule.id]:
        if remaining[i] > 0:
            s = rule.discount(cart.lines[i].unit_price)
            if s > 0:
                out.append(Instance(rule.id, (Part(i, 1, s),)))
    return sorted(out, key=Instance.sort_key)


class _Search:
    """Shared incumbent bookkeeping: flag subsets, cap, quality key (as the oracle)."""

    def __init__(self, cart: Cart, index: RuleIndex, max_evaluations: int, require):
        self.cart = cart
        self.index = index
        self.max_evaluations = max_evaluations
        self.require = require
        self.best = None            # (quality key, selection, priced)
        self.evaluations = 0
        self.nodes = 0
        self.truncated = False

    def consider(self, sel: Selection, unit_total: int | None = None) -> None:
        # With no flag rules the candidate's total is just subtotal - savings;
        # if that cannot beat the incumbent, skip the full pricing entirely.
        if (unit_total is not None and not self.index.flags
                and self.best_total is not None and unit_total > self.best_total):
            return
        for with_flags in _flag_subsets(sel, self.index.flags):
            if self.evaluations >= self.max_evaluations:
                self.truncated = True
                return
            cand = canonical(with_flags)
            priced = price_selection(self.cart, self.index.by_id, cand)
            self.evaluations += 1
            if self.require is not None and self.require not in {a.rule_id for a in priced.applied}:
                continue
            key = _quality_key(cand, priced, self.index.by_id)
            if self.best is None or key < self.best[0]:
                self.best = (key, cand, priced)

    @property
    def best_total(self):
        return None if self.best is None else self.best[2].total

    def result(self):
        if self.best is None:
            assert self.require is not None, "root selection is always evaluated"
            return None
        _, sel, priced = self.best
        return OptimizeResult(
            selection=sel, priced=priced, optimal=not self.truncated,
            evaluations=self.evaluations, nodes=self.nodes,
            eligible_ids=tuple(r.id for r in self.index.eligible),
            rejections=self.index.rejections,
        )


# --------------------------------------------------------------------------- generic search
def _flag_saving_upper(index: RuleIndex, base_max: int) -> int:
    """An upper bound on what all flags together could still save (admissibility aid)."""
    cart = index.cart
    total = 0
    for r in index.flags:
        if is_stackable_unit(r):
            lines = index.matching_lines[r.id]
            units_n = sum(cart.lines[i].qty for i in lines)
            if r.percent is not None:
                total += r.discount(base_max) + units_n      # per-unit rounding safety
            else:
                gross = sum(cart.lines[i].unit_price * cart.lines[i].qty for i in lines)
                total += min(units_n * r.amount, gross)
        else:                                               # order-level: discount on the running total
            total += r.discount(base_max)
    return total


def _bound_generic(search: _Search, sel: Selection) -> int:
    """Optimistic (never too high) lower bound on the total reachable from `sel`."""
    index, cart = search.index, search.cart
    saved = sum(inst.saving for inst in sel.instances)
    future = sum(sel.remaining[i] * index.max_consuming_saving[i] for i in range(len(cart.lines)))
    after_min = max(0, cart.subtotal - saved - future)
    return max(0, after_min - _flag_saving_upper(index, cart.subtotal - saved))


def _greedy_selection(cart: Cart, index: RuleIndex) -> Selection:
    """Repeatedly take the best-saving legal application; only an incumbent seed."""
    sel = start(cart)
    while True:
        best = None                     # (saving, selection)
        for rule in index.relevant_consuming(sel.remaining):
            for inst in generate_instances_indexed(rule, cart, index, sel.remaining):
                if check_instance(sel, rule, inst) is None and (best is None or inst.saving > best[0]):
                    best = (inst.saving, add_instance(sel, rule, inst))
        if best is None:
            return sel
        sel = best[1]


def _optimize_generic(search: _Search) -> None:
    cart, index = search.cart, search.index
    search.consider(_greedy_selection(cart, index))
    seen: set = set()
    stack = [start(cart)]
    while stack and not search.truncated:
        sel = stack.pop()
        sig = tuple(sorted(inst_key(i) for i in sel.instances))
        if sig in seen:
            continue
        seen.add(sig)
        search.nodes += 1
        bound = _bound_generic(search, sel)
        if search.best_total is not None and bound > search.best_total:
            continue
        search.consider(sel, unit_total=cart.subtotal - sum(i.saving for i in sel.instances))
        if search.truncated:
            break
        if search.best_total is not None and bound > search.best_total:
            continue
        children = []
        for rule in index.relevant_consuming(sel.remaining):
            for inst in generate_instances_indexed(rule, cart, index, sel.remaining):
                if check_instance(sel, rule, inst) is None:
                    children.append((inst.saving, add_instance(sel, rule, inst)))
        children.sort(key=lambda c: -c[0])                  # stable: best saving explored first
        stack.extend(child for _s, child in reversed(children))


# --------------------------------------------------------------------------- per-unit search
def _optimize_per_unit(search: _Search) -> None:
    """Branch on units in line order: each unit goes to one rule or stays unconsumed.

    Used when no BXGY/bundle rule is eligible, so every application consumes
    exactly one unit and the assignment view is exact.
    """
    cart, index = search.cart, search.index
    units = index.units
    n_lines = len(cart.lines)
    if not index.consuming:
        search.nodes = 1
        search.consider(start(cart))
        return

    # Dominated per-unit rules: same matching lines, priority and group, and a
    # discount >= another rule's on every matching line (smaller id breaks an
    # exact tie). Swapping every application of the dominated rule to its
    # dominator never worsens the total or the tie-break, so it can be dropped
    # from the search. Unsafe with an order threshold (a bigger discount can
    # lose the threshold) and never for the `require`d rule (trace evidence).
    dominated: set[str] = set()
    if not any(isinstance(r, OrderThreshold) for r in index.flags):
        buckets: dict[tuple, list] = {}
        for r in index.consuming:
            buckets.setdefault((index.matching_lines[r.id], r.priority, r.exclusivity_group), []).append(r)
        for (lines, _prio, _grp), bucket in buckets.items():
            if len(bucket) < 2:
                continue
            prices = [cart.lines[i].unit_price for i in lines]
            for b in bucket:
                if b.id == search.require:
                    continue
                b_disc = [b.discount(p) for p in prices]
                for a in bucket:
                    if a is b:
                        continue
                    a_disc = [a.discount(p) for p in prices]
                    if all(x >= y for x, y in zip(a_disc, b_disc)) and (
                            any(x > y for x, y in zip(a_disc, b_disc)) or a.id < b.id):
                        dominated.add(b.id)
                        break

    line_of = [i for i, _p in units]
    dead = [not index.consuming_by_line[i] for i in line_of]     # no rule can ever take this unit
    max_unit = [index.max_consuming_saving[i] for i in line_of]
    stackable = [r for r in index.flags if is_stackable_unit(r)]
    order = [r for r in index.flags if not is_stackable_unit(r)]
    require_rule = index.by_id.get(search.require) if search.require else None
    require_consuming = require_rule is not None and require_rule in index.consuming

    def advance(pos: int) -> int:
        while pos < len(units) and dead[pos]:
            pos += 1
        return pos

    suffix_max = [0] * (len(units) + 1)          # suffix sums of max_unit for the no-flag bound
    for p in range(len(units) - 1, -1, -1):
        suffix_max[p] = suffix_max[p + 1] + max_unit[p]
    no_flags = not index.flags
    subtotal = cart.subtotal                     # property recomputes a sum; read it once

    def bound(pos, residuals, saving) -> int:
        if no_flags:
            # residuals total is subtotal - saving; remaining units can each
            # still save at most max_unit (suffix sums make this O(1)).
            return subtotal - saving - suffix_max[pos]
        res = list(residuals)
        for p in range(pos, len(units)):
            res[p] -= max_unit[p]
        for r in stackable:
            for p in index.stackable_units[r.id]:
                res[p] -= r.discount(res[p])
        total = sum(res)
        for r in order:
            total -= r.discount(total)
        return total

    def selection_of(node) -> Selection:
        pos, _res, _sav, groups, instances, consumed = node
        remaining = tuple(cart.lines[i].qty - consumed[i] for i in range(n_lines))
        return Selection(remaining, groups, instances, ())

    def applied(node, rule_id) -> bool:
        return any(inst.rule_id == rule_id for inst in node[4])

    # node = (pos, residuals, saving, groups, instances, consumed-per-line)
    root = (advance(0), tuple(p for _i, p in units), 0, (), (), (0,) * n_lines)

    greedy = root                        # incumbent seed: best saving per unit, greedily
    while greedy[0] < len(units):
        pos, res, sav, groups, instances, consumed = greedy
        line, price = units[pos]
        options = _unit_options(index, groups, line, price, dominated)
        if options:
            rule, inst_saving = options[0]
            res = res[:pos] + (res[pos] - inst_saving,) + res[pos + 1:]
            sav += inst_saving
            groups = _claim(groups, rule)
            instances = instances + (Instance(rule.id, (Part(line, 1, inst_saving),)),)
            consumed = consumed[:line] + (consumed[line] + 1,) + consumed[line + 1:]
        greedy = (advance(pos + 1), res, sav, groups, instances, consumed)
    search.consider(selection_of(greedy))

    options_cache: dict = {}

    def options_for(line, price, groups):
        key = (line, groups)
        hit = options_cache.get(key)
        if hit is None:
            hit = _unit_options(index, groups, line, price, dominated)
            options_cache[key] = hit
        return hit

    stack = [root]
    while stack and not search.truncated:
        node = stack.pop()
        search.nodes += 1
        pos, res, sav, groups, instances, consumed = node
        node_bound = bound(pos, res, sav)
        if search.best_total is not None and node_bound > search.best_total:
            continue
        # With no flag rules the node's total is known arithmetically; if it
        # cannot beat the incumbent, don't even build its Selection.
        if not (no_flags and search.best_total is not None
                and subtotal - sav > search.best_total):
            search.consider(selection_of(node), unit_total=subtotal - sav)
        if search.truncated or pos >= len(units):
            continue
        if search.best_total is not None and node_bound > search.best_total:
            continue
        if require_consuming and not applied(node, search.require):
            lines_left = {line_of[p] for p in range(pos, len(units))}
            owner = dict(groups).get(require_rule.exclusivity_group) if require_rule.exclusivity_group else None
            if not (set(index.matching_lines[search.require]) & lines_left) or (
                    owner is not None and owner != search.require):
                continue                # the required rule can never be applied below here
        line, price = units[pos]
        best_total = search.best_total
        children = []
        skip = selection_of_skip(node, advance)
        if best_total is None or bound(skip[0], res, sav) <= best_total:
            children.append(skip)
        for rule, inst_saving in options_for(line, price, groups):
            new_sav = sav + inst_saving
            child_pos = advance(pos + 1)
            # Prune at expansion with the same admissible bound (strictly
            # worse only, so equal-total tie-break candidates survive).
            if best_total is not None and no_flags and \
                    subtotal - new_sav - suffix_max[child_pos] > best_total:
                continue
            new_res = res[:pos] + (res[pos] - inst_saving,) + res[pos + 1:]
            if best_total is not None and not no_flags and \
                    bound(child_pos, new_res, new_sav) > best_total:
                continue
            new_consumed = consumed[:line] + (consumed[line] + 1,) + consumed[line + 1:]
            children.append(((child_pos, new_res, new_sav, _claim(groups, rule),
                              instances + (Instance(rule.id, (Part(line, 1, inst_saving),)),),
                              new_consumed)))
        stack.extend(reversed(children))


def selection_of_skip(node, advance):
    pos, res, sav, groups, instances, consumed = node
    return (advance(pos + 1), res, sav, groups, instances, consumed)


def _claim(groups: tuple, rule) -> tuple:
    if rule.exclusivity_group is None:
        return groups
    return tuple(sorted(dict(groups, **{rule.exclusivity_group: rule.id}).items()))


def _unit_options(index: RuleIndex, groups: tuple, line: int, price: int, dominated=frozenset()):
    """Rules that may take one unit of `line`, best saving first (deterministic)."""
    owner_by_group = dict(groups)
    out = []
    for rid in index.consuming_by_line[line]:
        if rid in dominated:
            continue
        rule = index.by_id[rid]
        owner = owner_by_group.get(rule.exclusivity_group) if rule.exclusivity_group else None
        if owner is not None and owner != rule.id:
            continue
        saving = rule.discount(price)
        if saving > 0:
            out.append((rule, saving))
    out.sort(key=lambda rs: (-rs[1], -rs[0].priority, rs[0].id))
    return out


# --------------------------------------------------------------------------- entry point
def optimize_fast(cart: Cart, rules: Sequence, max_evaluations: int = DEFAULT_MAX_EVALUATIONS,
                  require: str | None = None, prepared: PreparedRules | None = None) -> OptimizeResult | None:
    """Drop-in faster replacement for optimizer.optimize (same result unless capped).

    `prepared` optionally supplies cart-independent rule descriptors prepared
    once for an immutable rule list (e.g. a published rule-set version); it is
    ignored unless it was built from exactly these rule objects.
    """
    index = RuleIndex.build(cart, rules, prepared)
    search = _Search(cart, index, max_evaluations, require)
    if any(isinstance(r, (BuyXGetY, BundlePrice)) for r in index.consuming):
        _optimize_generic(search)
    else:
        _optimize_per_unit(search)
    return search.result()
