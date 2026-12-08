"""Shared data generator for the harness: a synthetic catalogue, rule sets and carts.

Shape (my assumptions, stated in the README):
- 5,000 SKUs in 50 categories; 20% of SKUs are "popular" and get 80% of
  rule targets and cart picks (promotions follow what people buy).
- Rule mix: 40% percent off, 20% fixed off, 15% buy-X-get-Y, 10% bundle,
  10% order-level (with a spend threshold), 5% customer-gated percent off.
- Item rules target 1-5 SKUs; 1 in 10 targets a whole category.
- 15% of rules sit in one of 25 exclusivity groups.
- 3% are stackable 5% top-ups on a whole category (e.g. a loyalty bonus).
"""

import random

N_SKUS, N_CATEGORIES = 5000, 50
POPULAR = N_SKUS // 5


def sku_name(i: int) -> str:
    return f"S{i:04d}"


def category_of(i: int) -> str:
    return f"cat{i % N_CATEGORIES:02d}"


def unit_price(i: int) -> int:
    return 199 + (i * 7919) % 9800  # stable pseudo-random price, 1.99 .. 99.99


def pick_sku(rng: random.Random) -> int:
    return rng.randrange(POPULAR) if rng.random() < 0.8 else rng.randrange(N_SKUS)


def _match(rng: random.Random) -> dict:
    if rng.random() < 0.1:
        return {"categories": [category_of(rng.randrange(N_CATEGORIES))]}
    return {"skus": sorted({sku_name(pick_sku(rng)) for _ in range(rng.randint(1, 5))})}


def random_rule(rng: random.Random, n: int) -> dict:
    rule = {"id": f"R{n:04d}", "priority": rng.randint(0, 3)}
    if rng.random() < 0.03:
        category = {"categories": [category_of(rng.randrange(N_CATEGORIES))]}
        return {**rule, "stackable": True, "benefit": {"type": "percent_off", "bp": 500, "match": category}}
    if rng.random() < 0.15:
        rule["exclusivity_group"] = f"G{rng.randrange(25):02d}"
    roll = rng.random()
    if roll < 0.40:
        rule["benefit"] = {
            "type": "percent_off",
            "bp": rng.choice([500, 1000, 1500, 2000, 3000]),
            "match": _match(rng),
        }
    elif roll < 0.60:
        rule["benefit"] = {
            "type": "fixed_off",
            "amount": rng.choice([100, 200, 500]),
            "match": _match(rng),
        }
    elif roll < 0.75:
        match = _match(rng)
        rule["benefit"] = {
            "type": "buy_x_get_y",
            "buy": {"match": match, "qty": rng.randint(1, 2)},
            "get": {"match": match, "qty": 1},
        }
    elif roll < 0.85:
        a, b = sku_name(pick_sku(rng)), sku_name(pick_sku(rng))
        items = [{"match": {"skus": [a]}, "qty": 1}, {"match": {"skus": [b]}, "qty": 1}]
        rule["benefit"] = {
            "type": "bundle_price",
            "items": items,
            "price": rng.randint(5, 150) * 100,
        }
    elif roll < 0.95:
        if rng.random() < 0.5:
            rule["benefit"] = {"type": "order_fixed_off", "amount": rng.choice([500, 1000, 2000])}
        else:
            rule["benefit"] = {"type": "order_percent_off", "bp": rng.choice([500, 1000])}
        rule["conditions"] = {"min_subtotal": rng.choice([5000, 10000, 20000])}
    else:
        rule["benefit"] = {"type": "percent_off", "bp": 2000, "match": _match(rng)}
        cond = {"once_per_30_days": True} if rng.random() < 0.5 else {"nth_visit_in_month": rng.randint(2, 5)}
        rule["conditions"] = cond
    return rule


def random_ruleset(rng: random.Random, n_rules: int, version: int = 1) -> dict:
    return {"version": version, "rules": [random_rule(rng, n) for n in range(n_rules)]}


def random_cart(rng: random.Random, n_lines: int) -> dict:
    chosen: list[int] = []
    while len(chosen) < n_lines:
        i = pick_sku(rng)
        if i not in chosen:
            chosen.append(i)
    return {
        "lines": [
            {
                "sku": sku_name(i),
                "category": category_of(i),
                "unit_price": unit_price(i),
                "qty": rng.randint(1, 3),
            }
            for i in chosen
        ]
    }
