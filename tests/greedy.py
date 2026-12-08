"""Deliberately greedy pricer, kept only as a foil for the engine.

Rules are taken in (-priority, id) order; each grabs whatever unused units it can.
No backtracking, so it can lock in a worse combination. Supports only the rule
types used by the greedy-wrong goldens.
"""


def _matches(match: dict, unit: dict) -> bool:
    return unit["sku"] in match.get("skus", []) or unit["category"] in match.get("categories", [])


def greedy_total(ruleset: dict, cart: dict) -> int:
    units = [line for line in cart["lines"] for _ in range(line["qty"])]
    used = [False] * len(units)
    used_groups = set()
    saving = 0
    for rule in sorted(ruleset["rules"], key=lambda r: (-r.get("priority", 0), r["id"])):
        group = rule.get("exclusivity_group")
        if group is not None and group in used_groups:
            continue
        benefit = rule["benefit"]
        free = [i for i, u in enumerate(units) if not used[i]]
        rule_saving = 0
        if benefit["type"] == "percent_off":
            for i in free:
                if _matches(benefit["match"], units[i]):
                    used[i] = True
                    rule_saving += (units[i]["unit_price"] * benefit["bp"] + 5000) // 10000
        elif benefit["type"] == "buy_x_get_y":
            buy = [i for i in free if _matches(benefit["buy"]["match"], units[i])]
            buy = buy[: benefit["buy"]["qty"]]
            get = [i for i in free if i not in buy and _matches(benefit["get"]["match"], units[i])]
            get = sorted(get, key=lambda i: units[i]["unit_price"])[: benefit["get"]["qty"]]
            if len(buy) == benefit["buy"]["qty"] and len(get) == benefit["get"]["qty"]:
                for i in buy + get:
                    used[i] = True
                rule_saving = sum(units[i]["unit_price"] for i in get)
        else:
            raise ValueError(f"greedy foil does not support {benefit['type']}")
        if rule_saving and group is not None:
            used_groups.add(group)
        saving += rule_saving
    return sum(u["unit_price"] for u in units) - saving
