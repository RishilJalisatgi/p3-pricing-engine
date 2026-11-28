"""Two naive greedy pricers used ONLY to prove the golden 'greedy_fails' carts really defeat greedy.

mode="saving": repeatedly take the legal application with the largest immediate saving.
mode="input":  go through rules in input order, applying each as often as it fits.
Both then add every legal stackable/order-level rule in priority order (no subset search),
and no backtracking. They reuse the engine's own legality checks.
"""
from app.engine.eligibility import split_rules
from app.engine.evaluate import price_selection
from app.engine.promotions import generate_instances
from app.engine.rules import is_order_level, is_stackable_unit, is_unit_consuming
from app.engine.selection import add_flag, add_instance, check_flag, check_instance, start


def greedy_total(cart, rules, mode="saving") -> int:
    eligible, _ = split_rules(cart, rules)
    consuming = [r for r in eligible if is_unit_consuming(r)]
    flags = sorted((r for r in eligible if is_stackable_unit(r) or is_order_level(r)), key=lambda r: (-r.priority, r.id))
    sel = start(cart)
    if mode == "saving":
        while True:
            best = None
            for rule in consuming:
                for inst in generate_instances(rule, cart, sel.remaining):
                    if check_instance(sel, rule, inst) is None and (best is None or inst.saving > best[1].saving):
                        best = (rule, inst)
            if best is None:
                break
            sel = add_instance(sel, *best)
    else:
        for rule in consuming:
            while True:
                legal = [i for i in generate_instances(rule, cart, sel.remaining) if check_instance(sel, rule, i) is None]
                if not legal:
                    break
                sel = add_instance(sel, rule, legal[0])
    for rule in flags:
        if check_flag(sel, rule) is None:
            sel = add_flag(sel, rule)
    return price_selection(cart, {r.id: r for r in rules}, sel).total
