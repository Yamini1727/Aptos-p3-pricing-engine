"""Brute-force oracle: tries EVERY valid way to apply the rules to a tiny cart.

Written independently of app/engine (no imports from it) so a shared bug can't
hide. Exponential on purpose; only for carts of a few units.

1. Conditions filter the rules: active window, spend threshold (on the subtotal),
   Nth visit, once per 30 days; a customer condition with no customer state fails.
2. Search space: any set of disjoint multi-unit applications; then each remaining
   unit gets any matching per-unit rule or none; then any one order rule or none.
   Invalid if an exclusivity group has two rules used.
3. Stackable rules then apply to every matching unit, in (-priority, id) order,
   each on the price left after the unit's other rule(s).
Best = min of (total, net after item rules, minus the main (non-stackable) item
discount, rule key per unit in cart order, order rule key), rule key =
(-priority, id), "no rule" sorting last.
"""

from datetime import datetime
from itertools import combinations, product

NONE = (1, 0, "")
DEFAULT_NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")


def _key(rule):
    return (0, -rule.get("priority", 0), rule["id"])


def _hits(match, unit):
    return unit["sku"] in match.get("skus", []) or unit["category"] in match.get("categories", [])


def _pct(amount, bp):
    q, r = divmod(amount * bp, 10000)
    return q + (1 if 2 * r >= 10000 else 0)


def _unit_saving(rule, price):
    b = rule["benefit"]
    return _pct(price, b["bp"]) if b["type"] == "percent_off" else min(b["amount"], price)


def _split(total, prices):
    """Largest remainder; equal remainders go to the later unit."""
    whole = sum(prices)
    shares = [total * p // whole for p in prices]
    rests = [total * p % whole for p in prices]
    for i in sorted(range(len(prices)), key=lambda i: (-rests[i], -i))[: total - sum(shares)]:
        shares[i] += 1
    return shares


def _eligible(rule, subtotal, customer, now):
    cond = rule.get("conditions", {})
    if "active_from" in cond and now < datetime.fromisoformat(cond["active_from"]):
        return False
    if "active_to" in cond and now >= datetime.fromisoformat(cond["active_to"]):
        return False
    if subtotal < cond.get("min_subtotal", 0):
        return False
    if "nth_visit_in_month" in cond:
        visits = customer.get("visits_this_month")
        if visits is None or visits + 1 != cond["nth_visit_in_month"]:
            return False
    if cond.get("once_per_30_days"):
        used = customer.get("used_offers")
        if used is None or rule["id"] in used:
            return False
    return True


def _applications(rule, units):
    """{unit index: saving} for every single application of a multi-unit rule."""
    b = rule["benefit"]
    slots = [b["buy"], b["get"]] if b["type"] == "buy_x_get_y" else b["items"]
    found = []

    def fill(k, taken, picks):
        if k == len(slots):
            found.append(picks)
            return
        hits = [i for i in range(len(units)) if i not in taken and _hits(slots[k]["match"], units[i])]
        for chosen in combinations(hits, slots[k]["qty"]):
            fill(k + 1, taken | set(chosen), [*picks, chosen])

    fill(0, set(), [])
    result = []
    for picks in found:
        if b["type"] == "buy_x_get_y":
            buy, get = picks
            if max(units[i]["unit_price"] for i in get) > min(units[i]["unit_price"] for i in buy):
                continue
            result.append({**{i: 0 for i in buy}, **{i: units[i]["unit_price"] for i in get}})
        else:
            order = [i for pick in picks for i in pick]  # slot by slot, as listed in the rule
            prices = [units[i]["unit_price"] for i in order]
            total = sum(prices) - b["price"]
            if total > 0:
                result.append(dict(zip(order, _split(total, prices), strict=True)))
    return result


def oracle(ruleset: dict, cart: dict, customer: dict | None = None, now: datetime = DEFAULT_NOW) -> dict:
    customer = customer or {}
    units = [ln for ln in cart["lines"] for _ in range(ln["qty"])]
    subtotal = sum(u["unit_price"] for u in units)
    rules = [r for r in ruleset["rules"] if _eligible(r, subtotal, customer, now)]
    stackables = sorted((r for r in rules if r.get("stackable")), key=_key)
    rules = [r for r in rules if not r.get("stackable")]
    per_unit = [r for r in rules if r["benefit"]["type"] in ("percent_off", "fixed_off")]
    orders = [r for r in rules if r["benefit"]["type"].startswith("order_")]
    apps = [
        (r, s)
        for r in rules
        if r["benefit"]["type"] in ("buy_x_get_y", "bundle_price")
        for s in _applications(r, units)
    ]

    def app_sets(start, used):
        yield []
        for k in range(start, len(apps)):
            if used.isdisjoint(apps[k][1]):
                for rest in app_sets(k + 1, used | set(apps[k][1])):
                    yield [apps[k], *rest]

    best = None
    for chosen in app_sets(0, set()):
        owner = {i: (rule, s) for rule, saving in chosen for i, s in saving.items()}
        free = [i for i in range(len(units)) if i not in owner]
        options = [
            [None]
            + [
                r
                for r in per_unit
                if _hits(r["benefit"]["match"], units[i]) and _unit_saving(r, units[i]["unit_price"]) > 0
            ]
            for i in free
        ]
        for picks in product(*options):
            base = dict(owner)  # unit -> (rule, saving)
            for i, r in zip(free, picks, strict=True):
                base[i] = (r, _unit_saving(r, units[i]["unit_price"]) if r else 0)
            savings, net = {}, 0
            for rule, s in base.values():
                if rule:
                    savings[rule["id"]] = savings.get(rule["id"], 0) + s
            for i, u in enumerate(units):
                left = u["unit_price"] - base[i][1]
                for r in stackables:
                    if _hits(r["benefit"]["match"], u):
                        more = _unit_saving(r, left)
                        left -= more
                        if more:
                            savings[r["id"]] = savings.get(r["id"], 0) + more
                net += left
            unit_keys = tuple(_key(base[i][0]) if base[i][0] else NONE for i in range(len(units)))
            for order in [None, *orders]:
                ob = order["benefit"] if order else None
                disc = (
                    0
                    if not ob
                    else (_pct(net, ob["bp"]) if ob["type"] == "order_percent_off" else min(ob["amount"], net))
                )
                if order and disc == 0:
                    continue
                used = {r["id"]: r for r, _ in base.values() if r}
                if order:
                    used[order["id"]] = order
                groups = [r.get("exclusivity_group") for r in used.values() if r.get("exclusivity_group")]
                if len(groups) != len(set(groups)):
                    continue
                main = sum(s for _, s in base.values())
                cand = (net - disc, net, -main, unit_keys, _key(order) if order else NONE)
                if best is None or cand < best[0]:
                    best = (cand, {**savings, **({order["id"]: disc} if order else {})})
    return {"total": best[0][0], "savings": best[1]}
