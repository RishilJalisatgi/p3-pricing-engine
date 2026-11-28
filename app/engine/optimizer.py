"""Exact best-price optimizer (Stage 02, component C1).

Search space: every legal *selection* reachable by applying promotions one after
another, where each application takes the units its rule would take on the units
still free (see promotions.generate_instances), plus any legal subset of the
stackable / order-level rules (flags).

Algorithm: exhaustive depth-first search with duplicate-state elimination.
  * A node is a Selection. Its signature is the multiset of applied instances;
    permutations of the same applications reach the same signature and are
    expanded only once.
  * Every node is a valid cart pricing (no promotion is mandatory), so at every
    node we price every legal flag subset (exclusivity-aware) and keep the best.
  * Pruning comes from legality only: consumed units, exclusivity groups and
    ineligible rules never generate candidates. No heuristic is used.
Complexity: exponential in the worst case (number of distinct reachable
multisets x legal flag subsets). A hard cap `max_evaluations` on price
evaluations bounds the work; if it is hit the search stops, the best selection
found so far is returned and `optimal` is False. Otherwise `optimal` is True,
meaning the result is the global minimum over the search space above.

Tie-break (total order, fully deterministic) among selections with equal total:
  1. higher priorities of the applied rules (descending priority vector,
     lexicographic; a strict prefix, i.e. fewer rules, wins),
  2. lexicographically smaller sorted applied rule ids,
  3. lexicographically smaller canonical instance list, then smaller flag list
     (fewer / lower-index lines first; selections without no-effect rules win).
"""
from dataclasses import dataclass
from typing import Mapping, Sequence

from .eligibility import Rejection, split_rules
from .evaluate import Priced, price_selection
from .models import Cart
from .promotions import Instance, generate_instances
from .rules import is_order_level, is_stackable_unit, is_unit_consuming
from .selection import Selection, add_flag, add_instance, check_flag, check_instance, start

DEFAULT_MAX_EVALUATIONS = 200_000


@dataclass(frozen=True)
class OptimizeResult:
    selection: Selection              # canonical (instances sorted, flags sorted)
    priced: Priced
    optimal: bool                     # False only if the evaluation cap stopped the search
    evaluations: int
    nodes: int
    eligible_ids: tuple[str, ...]
    rejections: tuple[Rejection, ...] # static eligibility rejections


def inst_key(inst: Instance):
    return (inst.rule_id, tuple((p.line, p.n, p.saving) for p in inst.parts))


def canonical(sel: Selection) -> Selection:
    return Selection(
        sel.remaining, sel.groups,
        tuple(sorted(sel.instances, key=inst_key)),
        tuple(sorted(sel.flags)),
    )


def _signature(sel: Selection):
    return tuple(sorted(inst_key(i) for i in sel.instances))


def _quality_key(sel: Selection, priced: Priced, rmap: Mapping[str, object]):
    ids = sorted({a.rule_id for a in priced.applied})
    prios = sorted((rmap[i].priority for i in ids), reverse=True)
    return (
        priced.total,
        tuple(-p for p in prios),
        tuple(ids),
        tuple(inst_key(i) for i in sel.instances),
        sel.flags,
    )


def _flag_subsets(sel: Selection, flag_rules: Sequence):
    """All exclusivity-legal subsets of flag rules on top of `sel`, deterministic order."""
    def rec(pos: int, cur: Selection):
        if pos == len(flag_rules):
            yield cur
            return
        yield from rec(pos + 1, cur)                      # skip
        rule = flag_rules[pos]
        if check_flag(cur, rule) is None:                 # include
            yield from rec(pos + 1, add_flag(cur, rule))
    yield from rec(0, sel)


def optimize(cart: Cart, rules: Sequence, max_evaluations: int = DEFAULT_MAX_EVALUATIONS,
             require: str | None = None) -> OptimizeResult | None:
    """Best selection. If `require` is a rule id, only selections that actually apply that
    rule (saving > 0) are considered (used by the trace to explain rejections); returns
    None when no such selection exists."""
    eligible, rejections = split_rules(cart, rules)
    rmap = {r.id: r for r in rules}
    consuming = sorted((r for r in eligible if is_unit_consuming(r)), key=lambda r: (-r.priority, r.id))
    flag_rules = sorted(
        (r for r in eligible if is_stackable_unit(r) or is_order_level(r)),
        key=lambda r: (-r.priority, r.id),
    )

    best = None            # (key, selection, priced)
    evaluations = nodes = 0
    truncated = False
    seen: set = set()
    stack = [start(cart)]

    while stack and not truncated:
        sel = stack.pop()
        sig = _signature(sel)
        if sig in seen:
            continue
        seen.add(sig)
        nodes += 1

        for with_flags in _flag_subsets(sel, flag_rules):
            if evaluations >= max_evaluations:
                truncated = True
                break
            cand = canonical(with_flags)
            priced = price_selection(cart, rmap, cand)
            evaluations += 1
            key = _quality_key(cand, priced, rmap)
            if require is not None and require not in {a.rule_id for a in priced.applied}:
                continue
            if best is None or key < best[0]:
                best = (key, cand, priced)
        if truncated:
            break

        children = []
        for rule in consuming:
            for inst in generate_instances(rule, cart, sel.remaining):
                if check_instance(sel, rule, inst) is None:
                    children.append(add_instance(sel, rule, inst))
        stack.extend(reversed(children))   # deterministic expansion order

    if best is None:
        assert require is not None, "root selection is always evaluated"
        return None
    _, sel, priced = best
    return OptimizeResult(
        selection=sel, priced=priced, optimal=not truncated, evaluations=evaluations,
        nodes=nodes, eligible_ids=tuple(r.id for r in eligible), rejections=tuple(rejections),
    )
