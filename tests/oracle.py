"""Brute-force oracle: tries EVERY valid way to apply the rules to a tiny cart.

Written independently of app/engine (no imports from it) so a shared bug can't
hide. Exponential on purpose; only for carts of a few units. Conditions are not
modelled (tests use rules without them).

Search space: any set of disjoint multi-unit applications; then each remaining
unit gets any matching per-unit rule or none; then any one order rule or none.
Invalid if an exclusivity group has two rules used. Best = min of
(total, net after item rules, rule key per unit in cart order, order rule key),
rule key = (-priority, id), "no rule" sorting last.
"""

from itertools import combinations, product

NONE = (1, 0, "")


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


def _applications(rule, units):
    """(unit indexes, saving per unit) for every single application of a multi-unit rule."""
    b = rule["benefit"]
    if b["type"] == "buy_x_get_y":
        slots = [b["buy"], b["get"]]
    else:
        slots = b["items"]
    found = []

    def fill(k, taken, picks):
        if k == len(slots):
            found.append(picks)
            return
        hits = [
            i for i in range(len(units)) if i not in taken and _hits(slots[k]["match"], units[i])
        ]
        for chosen in combinations(hits, slots[k]["qty"]):
            fill(k + 1, taken | set(chosen), [*picks, chosen])

    fill(0, set(), [])
    result = []
    for picks in found:
        saving = {i: 0 for pick in picks for i in pick}
        if b["type"] == "buy_x_get_y":
            buy, get = picks
            if max(units[i]["unit_price"] for i in get) > min(units[i]["unit_price"] for i in buy):
                continue
            for i in get:
                saving[i] = units[i]["unit_price"]
        else:
            total = sum(units[i]["unit_price"] for i in saving) - b["price"]
            if total <= 0:
                continue
            saving[min(saving)] = total  # only the sum matters to the oracle
        result.append(saving)
    return result


def oracle(ruleset: dict, cart: dict) -> dict:
    units = [ln for ln in cart["lines"] for _ in range(ln["qty"])]
    subtotal = sum(u["unit_price"] for u in units)
    rules = ruleset["rules"]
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
                if _hits(r["benefit"]["match"], units[i])
                and _unit_saving(r, units[i]["unit_price"]) > 0
            ]
            for i in free
        ]
        for picks in product(*options):
            assign = {i: owner[i][0] for i in owner}
            assign.update(dict(zip(free, picks, strict=True)))
            item = sum(s for _, saving in chosen for s in saving.values())
            item += sum(
                _unit_saving(r, units[i]["unit_price"])
                for i, r in zip(free, picks, strict=True)
                if r
            )
            net = subtotal - item
            unit_keys = tuple(_key(assign[i]) if assign[i] else NONE for i in range(len(units)))
            for order in [None, *orders]:
                if order and subtotal < order.get("conditions", {}).get("min_subtotal", 0):
                    continue
                ob = order["benefit"] if order else None
                disc = (
                    0
                    if not ob
                    else (
                        _pct(net, ob["bp"])
                        if ob["type"] == "order_percent_off"
                        else min(ob["amount"], net)
                    )
                )
                if order and disc == 0:
                    continue
                used = {r["id"]: r for r in assign.values() if r}
                if order:
                    used[order["id"]] = order
                groups = [
                    r.get("exclusivity_group") for r in used.values() if r.get("exclusivity_group")
                ]
                if len(groups) != len(set(groups)):
                    continue
                cand = (net - disc, net, unit_keys, _key(order) if order else NONE)
                if best is None or cand < best[0]:
                    savings = {}
                    for rule, saving in chosen:
                        savings[rule["id"]] = savings.get(rule["id"], 0) + sum(saving.values())
                    for i, r in zip(free, picks, strict=True):
                        if r:
                            savings[r["id"]] = savings.get(r["id"], 0) + _unit_saving(
                                r, units[i]["unit_price"]
                            )
                    if order:
                        savings[order["id"]] = disc
                    best = (cand, savings)
    return {"total": best[0][0], "savings": best[1]}
