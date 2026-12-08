"""Greedy regret: how much would a naive greedy pricer overcharge on realistic carts?

Prices the same generated carts (500 rules, 30-line carts) with the engine and with
two greedy pricers from tests/greedy.py (each rule grabs units, no backtracking):
"priority" takes rules in priority order (a naive till system); "best_first" takes
the rule that saves most on its own first (a much stronger heuristic).
Customer-gated and stackable rules are left out, because the foil models
neither. Sanity check: greedy is never cheaper than the engine (the engine is
optimal), otherwise one of them breaks a rule.

Usage: python -m harness.regret [--carts 2000] [--out docs/results/regret.json]
"""

import argparse
import json
import random
import statistics
from datetime import datetime
from pathlib import Path

from app.engine import compile_ruleset, price
from harness.catalog import random_cart, random_ruleset
from tests.greedy import greedy_total

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--carts", type=int, default=2000)
    parser.add_argument("--rules", type=int, default=500)
    parser.add_argument("--lines", type=int, default=30)
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--out")
    args = parser.parse_args()
    rng = random.Random(args.seed)
    doc = random_ruleset(rng, args.rules)
    gated = {"once_per_30_days", "nth_visit_in_month"}
    doc["rules"] = [r for r in doc["rules"] if not gated & set(r.get("conditions", {})) and not r.get("stackable")]
    ruleset = compile_ruleset(doc)

    carts = [random_cart(rng, args.lines) for _ in range(args.carts)]
    best = [price(cart, ruleset, {}, NOW)["total"] for cart in carts]
    summary = {"carts": args.carts, "rules": len(doc["rules"]), "lines": args.lines}
    for name, order in (("priority", "priority"), ("best_first", "saving")):
        over, pct_over, cheaper = [], [], 0
        for cart, total in zip(carts, best, strict=True):
            greedy = greedy_total(doc, cart, order)
            if greedy < total:
                cheaper += 1
            elif greedy > total:
                over.append(greedy - total)
                pct_over.append((greedy - total) / total * 100 if total else 0.0)
        summary[name] = {
            "overcharged_carts_pct": round(100 * len(over) / args.carts, 1),
            "avg_overcharge": round(statistics.mean(over)) if over else 0,
            "avg_overcharge_pct": round(statistics.mean(pct_over), 2) if over else 0,
            "worst_overcharge": max(over, default=0),
            "worst_overcharge_pct": round(max(pct_over, default=0), 2),
            "cheaper_than_engine": cheaper,
        }
    print(json.dumps(summary, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
