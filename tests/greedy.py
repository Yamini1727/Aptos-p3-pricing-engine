"""Deliberately greedy pricer, kept only as a foil for the engine.

Rules are taken in (-priority, id) order (or, with order="saving", biggest
stand-alone saving on this cart first); each grabs whatever unused units it
can (multi-unit rules as many times as they fit), then the first eligible order
rule applies. No backtracking, so it can lock in a worse combination.
Customer conditions and time windows are not modelled.
"""


def _matches(match: dict, unit: dict) -> bool:
    return unit["sku"] in match.get("skus", []) or unit["category"] in match.get("categories", [])


def _pct(amount: int, bp: int) -> int:
    return (amount * bp + 5000) // 10000


def _free(units, used, match, exclude=()):
    """Unused units matching `match`, in cart order."""
    return [i for i, u in enumerate(units) if not used[i] and i not in exclude and _matches(match, u)]


def _take(units, used, match, qty, exclude=()):
    hits = _free(units, used, match, exclude)
    return hits[:qty] if len(hits) >= qty else None


def _touches(rule: dict, cart: dict) -> bool:
    b = rule["benefit"]
    if b["type"].startswith("order_"):
        return True
    matches = (
        [b["match"]]
        if "match" in b
        else [b["buy"]["match"], b["get"]["match"]]
        if "buy" in b
        else [item["match"] for item in b["items"]]
    )
    return any(_matches(m, line) for m in matches for line in cart["lines"])


def _order(ruleset: dict, cart: dict, order: str) -> list[dict]:
    rules = sorted(ruleset["rules"], key=lambda r: (-r.get("priority", 0), r["id"]))
    if order == "priority":
        return rules
    rules = [r for r in rules if _touches(r, cart)]
    alone = {r["id"]: greedy_total({"rules": [r]}, cart) for r in rules}
    return sorted(rules, key=lambda r: (alone[r["id"]], -r.get("priority", 0), r["id"]))


def greedy_total(ruleset: dict, cart: dict, order: str = "priority") -> int:
    units = [line for line in cart["lines"] for _ in range(line["qty"])]
    subtotal = sum(u["unit_price"] for u in units)
    used = [False] * len(units)
    used_groups = set()
    saving = 0
    ordered = _order(ruleset, cart, order)
    for rule in ordered:
        group, b = rule.get("exclusivity_group"), rule["benefit"]
        if group in used_groups or subtotal < rule.get("conditions", {}).get("min_subtotal", 0):
            continue
        rule_saving = 0
        if b["type"] in ("percent_off", "fixed_off"):
            for i, u in enumerate(units):
                if not used[i] and _matches(b["match"], u):
                    used[i] = True
                    price = u["unit_price"]
                    rule_saving += _pct(price, b["bp"]) if b["type"] == "percent_off" else min(b["amount"], price)
        elif b["type"] == "buy_x_get_y":
            while (buy := _take(units, used, b["buy"]["match"], b["buy"]["qty"])) is not None:
                get = _free(units, used, b["get"]["match"], exclude=buy)
                get = sorted(get, key=lambda i: units[i]["unit_price"])[: b["get"]["qty"]]
                cheapest_buy = min(units[i]["unit_price"] for i in buy)
                if len(get) < b["get"]["qty"] or units[get[-1]]["unit_price"] > cheapest_buy:
                    break
                for i in buy + get:
                    used[i] = True
                rule_saving += sum(units[i]["unit_price"] for i in get)
        elif b["type"] == "bundle_price":
            while True:
                picked = []
                for item in b["items"]:
                    got = _take(units, used, item["match"], item["qty"], exclude=picked)
                    if got is None:
                        break
                    picked += got
                else:
                    gain = sum(units[i]["unit_price"] for i in picked) - b["price"]
                    if gain > 0:
                        for i in picked:
                            used[i] = True
                        rule_saving += gain
                        continue
                break
        else:  # order rule: applied at the end, below
            continue
        if rule_saving and group is not None:
            used_groups.add(group)
        saving += rule_saving
    net = subtotal - saving
    for rule in ordered:
        b = rule["benefit"]
        eligible = subtotal >= rule.get("conditions", {}).get("min_subtotal", 0)
        if b["type"].startswith("order_") and eligible and rule.get("exclusivity_group") not in used_groups:
            return net - (_pct(net, b["bp"]) if b["type"] == "order_percent_off" else min(b["amount"], net))
    return net
