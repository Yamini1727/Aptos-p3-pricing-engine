"""price(): conditions -> search -> lines, trace and trace hash. Pure: no I/O, no clock."""

import hashlib
import json
from datetime import datetime

from app.engine.rules import MAX_MONEY, MAX_TEXT, MULTI_UNIT, NO_RULE_KEY, PER_UNIT, CompiledRuleSet, Rule, is_text
from app.engine.search import NODE_BUDGET, Search, Sku, Solution, build_patterns, stack_savings
from app.engine.spread import spread

MAX_LINES, MAX_UNITS = 200, 500


class CartError(ValueError):
    pass


def _read_cart(cart: dict) -> list[Sku]:
    lines = cart.get("lines") if isinstance(cart, dict) else None
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        raise CartError(f"cart must be an object with a 'lines' list of at most {MAX_LINES} lines")
    merged: dict[str, Sku] = {}  # one entry per sku, first-seen order
    for line in lines:
        if not isinstance(line, dict):
            raise CartError("each line must be an object")
        sku, category = line.get("sku"), line.get("category")
        price, qty = line.get("unit_price"), line.get("qty")
        if not is_text(sku) or not is_text(category):
            raise CartError(f"each line needs a sku and a category: non-empty strings of at most {MAX_TEXT} characters")
        if type(price) is not int or not 0 <= price <= MAX_MONEY or type(qty) is not int or not 1 <= qty <= MAX_UNITS:
            raise CartError(f"line {sku}: unit_price must be an integer 0..{MAX_MONEY} and qty 1..{MAX_UNITS}")
        if sku in merged:
            first = merged[sku]
            if (first.price, first.category) != (price, category):
                raise CartError(f"sku {sku} appears twice with a different price or category")
            qty += first.qty
        merged[sku] = Sku(sku, category, price, qty)
    if sum(s.qty for s in merged.values()) > MAX_UNITS:
        raise CartError(f"at most {MAX_UNITS} units per cart")
    return list(merged.values())


def normalize_cart(cart: dict) -> dict:
    """The validated cart, one line per SKU (what gets stored and replayed)."""
    return {
        "lines": [{"sku": s.sku, "category": s.category, "unit_price": s.price, "qty": s.qty} for s in _read_cart(cart)]
    }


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


def _unit_rules(i: int, best: Solution) -> list[tuple[Rule | None, int]]:
    """For SKU i: (non-stackable rule, its saving) of each unit #1..#n, higher priority first."""
    units = [(p.rule, s) for p in best.apps for s in p.unit_savings[i]]
    units += [best.fill[i][::-1]] * best.left[i]
    return sorted(units, key=lambda u: (u[0].key if u[0] else NO_RULE_KEY, -u[1]))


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
    per_unit, multi, orders, stackables = [], [], [], []
    for rule in candidates:
        reason = _condition_failure(rule, subtotal, customer, now)
        if reason:
            rejected[rule.id] = reason
        elif rule.stackable:
            stackables.append(rule)
        elif rule.kind in PER_UNIT:
            per_unit.append(rule)
        elif rule.kind in MULTI_UNIT:
            multi.append(rule)
        else:
            orders.append(rule)
    stacked = frozenset(i for i, s in enumerate(skus) if any(r.match.hits(s.sku, s.category) for r in stackables))
    patterns, complete = [], True
    for rule in multi:
        found, all_found = build_patterns(rule, skus, stacked)
        complete &= all_found
        if found:
            patterns.extend(found)
        else:
            rejected[rule.id] = "no_matching_units"

    search = Search(skus, per_unit, patterns, orders, stackables, node_budget)
    best = search.run()

    # who got what: units and savings per applied rule, item discount per line
    units_by_rule: dict[str, list[str]] = {}
    saving_by_rule: dict[str, int] = {}
    item_discount = [0] * len(skus)
    for i, s in enumerate(skus):
        for n, (rule, saving) in enumerate(_unit_rules(i, best), start=1):
            unit = f"{s.sku}#{n}"
            if rule:
                units_by_rule.setdefault(rule.id, []).append(unit)
            for extra, more in zip(search.stack[i], stack_savings(search.stack[i], s.price - saving), strict=True):
                if more:
                    units_by_rule.setdefault(extra.id, []).append(unit)
                    saving_by_rule[extra.id] = saving_by_rule.get(extra.id, 0) + more
                    item_discount[i] += more
        fill_saving, fill_rule = best.fill[i]
        if fill_rule and best.left[i]:
            saving_by_rule[fill_rule.id] = saving_by_rule.get(fill_rule.id, 0) + fill_saving * best.left[i]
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
            {"rule": r.id, "units": units_by_rule[r.id], "saving": saving_by_rule[r.id]} for r in applied_rules
        ],
        "rejected": [{"rule": r.id, "reason": rejected[r.id]} for r in candidates if r.id in rejected],
        "version": ruleset.version,
    }
    if search.truncated or not complete:
        trace["search_truncated"] = True
    return {
        "version": ruleset.version,
        "subtotal": subtotal,
        "total": best.total,
        "lines": lines,
        "trace": trace,
        "trace_hash": trace_hash(trace),
    }
