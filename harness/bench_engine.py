"""Engine-only micro-benchmark: price() time on generated carts (no HTTP, no DB).

Default = the spec target: 500 active rules, 30-line carts.
Usage: python -m harness.bench_engine [--rules 500] [--lines 30] [--carts 2000] [--seed 1]
"""

import argparse
import random
import statistics
import time
from datetime import datetime

from app.engine import compile_ruleset, price
from harness.catalog import random_cart, random_ruleset

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rules", type=int, default=500)
    parser.add_argument("--lines", type=int, default=30)
    parser.add_argument("--carts", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    ruleset = compile_ruleset(random_ruleset(rng, args.rules))
    carts = [random_cart(rng, args.lines) for _ in range(args.carts)]
    times, truncated = [], 0
    for cart in carts:
        start = time.perf_counter()
        result = price(cart, ruleset, {}, NOW)
        times.append((time.perf_counter() - start) * 1000)
        truncated += bool(result["trace"].get("search_truncated"))
    q = statistics.quantiles(times, n=100)
    print(f"rules={args.rules} lines={args.lines} carts={args.carts}")
    print(f"p50={q[49]:.2f} ms  p95={q[94]:.2f} ms  p99={q[98]:.2f} ms  max={max(times):.2f} ms")
    print(f"search_truncated={truncated}")


if __name__ == "__main__":
    main()
