"""price(): conditions -> search -> lines, trace and trace hash. Pure: no I/O, no clock."""

import hashlib
import json
from datetime import datetime

from app.engine.rules import MULTI_UNIT, NO_RULE_KEY, PER_UNIT, CompiledRuleSet, Rule
from app.engine.search import NODE_BUDGET, Search, Sku, Solution, build_patterns
from app.engine.spread import spread


class CartError(ValueError):
    pass


def _read_cart(cart: dict) -> list[Sku]:
    lines = cart.get("lines") if isinstance(cart, dict) else None
    if not isinstance(lines, list):
        raise CartError("cart must be an object with a 'lines' list")
    merged: dict[str, Sku] = {}  # one entry per sku, first-seen order
    for line in lines:
        if not isinstance(line, dict):
            raise CartError("each line must be an object")
        sku, category = line.get("sku"), line.get("category")
        price, qty = line.get("unit_price"), line.get("qty")
        if not isinstance(sku, str) or not sku or not isinstance(category, str):
            raise CartError("each line needs a sku and a category (strings)")
        if type(price) is not int or price < 0 or type(qty) is not int or qty < 1:
            raise CartError(f"line {sku}: unit_price must be an integer >= 0 and qty >= 1")
        if sku in merged:
            first = merged[sku]
            if (first.price, first.category) != (price, category):
                raise CartError(f"sku {sku} appears twice with a different price or category")
            qty += first.qty
        merged[sku] = Sku(sku, category, price, qty)
    return list(merged.values())


def _condition_failure(rule: Rule, subtotal: int, customer: dict, now: datetime) -> str | None:
    if (rule.active_from and now < rule.active_from) or (rule.active_to and now >= rule.active_to):
        return "not_active"
    if subtotal < rule.min_subtotal:
        return "threshold_not_met"
    if rule.nth_visit is not None:
        visits = customer.get("visits_this_month")
        if visits is None:
            return "customer_state_unavailable"
        if visits + 1 != rule.nth_visit:
            return "visit_condition_not_met"
    if rule.once_per_30_days:
        used = customer.get("used_offers")
        if used is None:
            return "customer_state_unavailable"
        if rule.id in used:
            return "limit_already_used"
    return None


def _unit_rules(skus: list[Sku], best: Solution) -> list[list[Rule | None]]:
    """Per SKU, the rule given to each unit #1..#n (higher priority to lower index)."""
    result = []
    for i in range(len(skus)):
        units = [p.rule for p in best.apps for _ in range(p.consumption[i])]
        units += [best.fill[i][1]] * best.left[i]
        result.append(sorted(units, key=lambda r: r.key if r else NO_RULE_KEY))
    return result


def trace_hash(trace: dict) -> str:
    canonical = json.dumps(trace, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def price(
    cart: dict,
    ruleset: CompiledRuleSet,
    customer: dict,
    now: datetime,
    node_budget: int = NODE_BUDGET,
) -> dict:
    """Price a cart: the cheapest valid combination of rules, with an explanation trace."""
    if now.tzinfo is None:
        raise ValueError("now needs a time zone")
    skus = _read_cart(cart)
    subtotal = sum(s.price * s.qty for s in skus)
    candidates = ruleset.candidates([(s.sku, s.category) for s in skus])

    rejected: dict[str, str] = {}
    per_unit, patterns, orders = [], [], []
    for rule in candidates:
        reason = _condition_failure(rule, subtotal, customer, now)
        if reason:
            rejected[rule.id] = reason
        elif rule.kind in PER_UNIT:
            per_unit.append(rule)
        elif rule.kind in MULTI_UNIT:
            found = build_patterns(rule, skus)
            if found:
                patterns.extend(found)
            else:
                rejected[rule.id] = "no_matching_units"
        else:
            orders.append(rule)

    search = Search(skus, per_unit, patterns, orders, node_budget)
    best = search.run()

    # who got what: units and savings per applied rule, item discount per line
    units_by_rule: dict[str, list[str]] = {}
    saving_by_rule: dict[str, int] = {}
    item_discount = [0] * len(skus)
    for i, s in enumerate(skus):
        for n, rule in enumerate(_unit_rules(skus, best)[i], start=1):
            if rule:
                units_by_rule.setdefault(rule.id, []).append(f"{s.sku}#{n}")
        fill_saving, fill_rule = best.fill[i]
        if fill_rule and best.left[i]:
            saving_by_rule[fill_rule.id] = (
                saving_by_rule.get(fill_rule.id, 0) + fill_saving * best.left[i]
            )
            item_discount[i] += fill_saving * best.left[i]
    for p in best.apps:
        saving_by_rule[p.rule.id] = saving_by_rule.get(p.rule.id, 0) + p.saving
        for i, share in enumerate(p.sku_savings):
            item_discount[i] += share
    if best.order_rule:
        units_by_rule[best.order_rule.id] = []
        saving_by_rule[best.order_rule.id] = best.order_discount

    applied_rules = sorted((r for r in candidates if r.id in saving_by_rule), key=lambda r: r.key)
    applied_groups = {r.group: r.id for r in applied_rules if r.group is not None}
    for rule in candidates:
        if rule.id in saving_by_rule or rule.id in rejected:
            continue
        winner = applied_groups.get(rule.group)
        rejected[rule.id] = f"exclusive_with:{winner}" if winner else "worse_total"

    nets = [s.price * s.qty - item_discount[i] for i, s in enumerate(skus)]
    order_shares = spread(best.order_discount, nets)
    lines = []
    for i, s in enumerate(skus):
        amount = s.price * s.qty
        discount = item_discount[i] + order_shares[i]
        lines.append(
            {
                "sku": s.sku,
                "qty": s.qty,
                "unit_price": s.price,
                "amount": amount,
                "item_discount": item_discount[i],
                "order_discount": order_shares[i],
                "discount": discount,
                "paid": amount - discount,
            }
        )

    trace = {
        "applied": [
            {"rule": r.id, "units": units_by_rule[r.id], "saving": saving_by_rule[r.id]}
            for r in applied_rules
        ],
        "rejected": [
            {"rule": r.id, "reason": rejected[r.id]} for r in candidates if r.id in rejected
        ],
        "version": ruleset.version,
    }
    if search.truncated:
        trace["search_truncated"] = True
    return {
        "version": ruleset.version,
        "subtotal": subtotal,
        "total": best.total,
        "lines": lines,
        "trace": trace,
        "trace_hash": trace_hash(trace),
    }
