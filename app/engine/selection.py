"""Selection state: item-unit usage and exclusivity-group enforcement.

A Selection is an immutable record of what has been chosen so far. The optimizer
(Stage 02) walks over Selections; here we only define the legality rules:
  * a non-stackable promotion consumes its units; a unit can be consumed once
    ("unit_already_consumed" otherwise);
  * a rule in an exclusivity group excludes every OTHER rule of that group
    ("exclusive_with:<rule id>"); the same rule may be applied repeatedly;
  * stackable-unit and order-level rules consume nothing but still obey groups.
"""
from dataclasses import dataclass

from .models import Cart
from .promotions import Instance
from .rules import is_order_level, is_stackable_unit, is_unit_consuming


@dataclass(frozen=True)
class Selection:
    remaining: tuple[int, ...]                 # free units per cart line
    groups: tuple[tuple[str, str], ...] = ()   # (group, owner rule id), sorted
    instances: tuple[Instance, ...] = ()       # unit-consuming applications, in order
    flags: tuple[str, ...] = ()                # ids of selected stackable / order-level rules


def start(cart: Cart) -> Selection:
    return Selection(remaining=tuple(ln.qty for ln in cart.lines))


def _group_conflict(sel: Selection, rule) -> str | None:
    if rule.exclusivity_group is None:
        return None
    owner = dict(sel.groups).get(rule.exclusivity_group)
    if owner is not None and owner != rule.id:
        return f"exclusive_with:{owner}"
    return None


def _claim(sel: Selection, rule) -> tuple[tuple[str, str], ...]:
    if rule.exclusivity_group is None:
        return sel.groups
    return tuple(sorted(dict(sel.groups, **{rule.exclusivity_group: rule.id}).items()))


def check_instance(sel: Selection, rule, inst: Instance) -> str | None:
    """None if `inst` may be added to `sel`; otherwise the rejection reason."""
    if not is_unit_consuming(rule) or inst.rule_id != rule.id:
        return "invalid_instance"
    if any(sel.remaining[i] < n for i, n in inst.need().items()):
        return "unit_already_consumed"
    return _group_conflict(sel, rule)


def add_instance(sel: Selection, rule, inst: Instance) -> Selection:
    reason = check_instance(sel, rule, inst)
    if reason:
        raise ValueError(reason)
    remaining = list(sel.remaining)
    for i, n in inst.need().items():
        remaining[i] -= n
    return Selection(tuple(remaining), _claim(sel, rule), sel.instances + (inst,), sel.flags)


def check_flag(sel: Selection, rule) -> str | None:
    """Stackable-unit or order-level rule: only exclusivity can block it."""
    if not (is_stackable_unit(rule) or is_order_level(rule)):
        return "invalid_instance"
    if rule.id in sel.flags:
        return "already_selected"
    return _group_conflict(sel, rule)


def add_flag(sel: Selection, rule) -> Selection:
    reason = check_flag(sel, rule)
    if reason:
        raise ValueError(reason)
    return Selection(sel.remaining, _claim(sel, rule), sel.instances, sel.flags + (rule.id,))
