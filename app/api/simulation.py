"""Rule simulation (Level 3): what would recent real carts cost under a DRAFT rule set?

Each recent quote is repriced twice, under the live version and under the draft,
with the quote's own customer snapshot and time, so the only difference is the
rules. Read-only: the draft is never stored or published.
"""

from collections import Counter

from app.engine import price
from app.engine.rules import CompiledRuleSet


def simulate(quotes: list[dict], live: CompiledRuleSet, draft: CompiledRuleSet) -> dict:
    changes, applied = [], Counter()
    before_sum = after_sum = 0
    for q in quotes:
        before = price(q["cart"], live, q["customer_ctx"], q["priced_at"])
        after = price(q["cart"], draft, q["customer_ctx"], q["priced_at"])
        before_sum += before["total"]
        after_sum += after["total"]
        applied.update(a["rule"] for a in after["trace"]["applied"])
        if after["total"] != before["total"]:
            changes.append(
                {
                    "quote_id": str(q["id"]),
                    "live": before["total"],
                    "draft": after["total"],
                    "delta": after["total"] - before["total"],
                }
            )
    changes.sort(key=lambda c: (-abs(c["delta"]), c["quote_id"]))
    return {
        "live_version": live.version,
        "carts": len(quotes),
        "changed": len(changes),
        "revenue_live": before_sum,
        "revenue_draft": after_sum,
        "revenue_delta": after_sum - before_sum,
        "rule_use_in_draft": dict(sorted(applied.items(), key=lambda kv: (-kv[1], kv[0]))),
        "biggest_changes": changes[:5],
    }
