"""Engine-only micro-benchmark: price() time on random realistic carts (no HTTP, no DB).

Usage: python -m harness.bench_engine [--rules 200] [--carts 2000] [--seed 1]
"""

import argparse
import random
import statistics
import time
from datetime import datetime

from app.engine import compile_ruleset, price

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")
CATEGORIES = ["apparel", "shoes", "home", "beauty", "toys"]
SKUS = [f"sku{i}" for i in range(100)]


def category_of(sku: str) -> str:
    return CATEGORIES[int(sku[3:]) % len(CATEGORIES)]


def random_match(rng: random.Random) -> dict:
    if rng.random() < 0.3:
        return {"categories": [rng.choice(CATEGORIES)]}
    return {"skus": rng.sample(SKUS, rng.randint(1, 3))}


def random_rule(rng: random.Random, i: int) -> dict:
    kind = rng.choice(["percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "order"])
    rule = {"id": f"R{i:03d}", "priority": rng.randint(0, 3)}
    if rng.random() < 0.2:
        rule["exclusivity_group"] = f"G{rng.randint(0, 9)}"
    if kind == "percent_off":
        rule["benefit"] = {
            "type": kind,
            "bp": rng.choice([500, 1000, 2000, 4000]),
            "match": random_match(rng),
        }
    elif kind == "fixed_off":
        rule["benefit"] = {
            "type": kind,
            "amount": rng.choice([100, 250, 500]),
            "match": random_match(rng),
        }
    elif kind == "buy_x_get_y":
        match = random_match(rng)
        rule["benefit"] = {
            "type": kind,
            "buy": {"match": match, "qty": rng.randint(1, 2)},
            "get": {"match": match, "qty": 1},
        }
    elif kind == "bundle_price":
        items = [{"match": {"skus": [s]}, "qty": 1} for s in rng.sample(SKUS, 2)]
        rule["benefit"] = {"type": kind, "items": items, "price": rng.choice([1500, 2500, 4000])}
    else:
        rule["benefit"] = {"type": "order_fixed_off", "amount": rng.choice([200, 500])}
        rule["conditions"] = {"min_subtotal": rng.choice([5000, 10000])}
    return rule


def random_cart(rng: random.Random) -> dict:
    skus = rng.sample(SKUS, rng.randint(1, 10))
    return {
        "lines": [
            {
                "sku": s,
                "category": category_of(s),
                "unit_price": rng.randint(1, 50) * 100,
                "qty": rng.randint(1, 4),
            }
            for s in skus
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rules", type=int, default=200)
    parser.add_argument("--carts", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    ruleset = compile_ruleset(
        {"version": 1, "rules": [random_rule(rng, i) for i in range(args.rules)]}
    )
    carts = [random_cart(rng) for _ in range(args.carts)]
    times, truncated = [], 0
    for cart in carts:
        start = time.perf_counter()
        result = price(cart, ruleset, {}, NOW)
        times.append((time.perf_counter() - start) * 1000)
        truncated += bool(result["trace"].get("search_truncated"))
    q = statistics.quantiles(times, n=100)
    print(f"rules={args.rules} carts={args.carts}")
    print(f"p50={q[49]:.2f} ms  p95={q[94]:.2f} ms  p99={q[98]:.2f} ms  max={max(times):.2f} ms")
    print(f"search_truncated={truncated}")


if __name__ == "__main__":
    main()
