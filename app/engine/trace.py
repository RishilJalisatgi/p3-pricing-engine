"""Explanation trace (C2): JSON-serialisable, deterministic account of a quote.

{ "version": <rule_set_version passthrough or None>,
  "optimal": bool,
  "subtotal", "final_discount", "final_total": ints (minor units),
  "applied":  [{"rule", "kind", "units", "saving"}],      # phase order: unit, stackable, order
  "rejected": [{"rule", "reason", "detail"?}] }           # sorted by rule id

Every rule id appears exactly once, in `applied` or `rejected`.
Rejection reasons:
  ineligible            static gate failed (detail says why: visit count, 30-day window, no items...)
  threshold_not_met     spend threshold not reached (statically or after item discounts)
  exclusive_with:<id>   a different rule of the same exclusivity group was selected
  worse_total           eligible, but every selection that uses it costs more; detail gives
                        best_total_with_rule and, when units are contested, units_consumed_by
  tie_break_lost        a selection using it has exactly the same total; lost the tie-break
  no_effect             selected rule would not change the price
  no_beneficial_application  eligible, but no way to apply it saves anything (e.g. bundle >= list price)
  not_selected_search_limit  evaluation cap hit, so optimality (and worse_total) cannot be claimed
"""
from typing import Optional, Sequence

from .models import Cart
from .optimizer import DEFAULT_MAX_EVALUATIONS, OptimizeResult, optimize
from .promotions import generate_instances
from .rules import is_unit_consuming
from .selection import start


def _blockers(rule, cart: Cart, result: OptimizeResult) -> list[str]:
    if not is_unit_consuming(rule):
        return []
    lines = {p.line for inst in generate_instances(rule, cart, start(cart).remaining) for p in inst.parts}
    return sorted({i.rule_id for i in result.selection.instances
                   if i.rule_id != rule.id and any(p.line in lines for p in i.parts)})


def _reject(rule, cart, rules, result, max_evaluations, optimizer=optimize) -> dict:
    out = {"rule": rule.id}
    skipped = {s.rule_id: s.reason for s in result.priced.skipped}
    owner = dict(result.selection.groups).get(rule.exclusivity_group) if rule.exclusivity_group else None

    if rule.id in skipped:
        out["reason"] = skipped[rule.id]
    elif owner is not None and owner != rule.id:
        out["reason"] = f"exclusive_with:{owner}"
    elif not result.optimal:
        out["reason"] = "not_selected_search_limit"
    else:
        forced = optimizer(cart, rules, max_evaluations, require=rule.id)
        if forced is None:
            out["reason"] = "no_beneficial_application"
        elif not forced.optimal:
            out["reason"] = "not_selected_search_limit"
        elif forced.priced.total > result.priced.total:
            out["reason"] = "worse_total"
            detail = f"best_total_with_rule={forced.priced.total}"
            blockers = _blockers(rule, cart, result)
            if blockers:
                detail += f";units_consumed_by={','.join(blockers)}"
            out["detail"] = detail
        else:
            out["reason"] = "tie_break_lost"
            out["detail"] = f"equal_total={forced.priced.total}"
    return out


def build_trace(cart: Cart, rules: Sequence, result: OptimizeResult, version=None,
                max_evaluations: int = DEFAULT_MAX_EVALUATIONS, optimizer=optimize,
                prepared=None) -> dict:
    """`optimizer` is injectable so the fast engine (C5) explains rejections with its
    own capped re-searches instead of the Level 1 oracle; same signature, same output.
    `prepared` optionally supplies the id-sorted rule order prepared for this rule list."""
    applied = [
        {"rule": a.rule_id, "kind": a.kind, "units": list(a.units), "saving": a.saving}
        for a in result.priced.applied
    ]
    applied_ids = {a["rule"] for a in applied}
    rejected = []
    static = {r.rule_id: r for r in result.rejections}
    ordered = prepared.sorted_by_id if (prepared is not None and prepared.matches(rules)) \
        else sorted(rules, key=lambda r: r.id)
    for rule in ordered:
        if rule.id in applied_ids:
            continue
        if rule.id in static:
            rej = static[rule.id]
            item = {"rule": rule.id, "reason": rej.reason}
            if rej.detail:
                item["detail"] = rej.detail
            rejected.append(item)
        else:
            rejected.append(_reject(rule, cart, rules, result, max_evaluations, optimizer))
    p = result.priced
    return {
        "version": version,
        "optimal": result.optimal,
        "subtotal": p.subtotal,
        "final_discount": p.discount,
        "final_total": p.total,
        "applied": applied,
        "rejected": rejected,
    }
