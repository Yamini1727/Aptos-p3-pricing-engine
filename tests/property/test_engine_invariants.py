"""Money invariants on spec-size carts (30 lines, 500 rules), too big for the oracle."""

import random
from datetime import datetime

import pytest

from app.engine import compile_ruleset, price
from harness.catalog import random_cart, random_ruleset

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")


@pytest.fixture(scope="module")
def rulesets():
    doc = random_ruleset(random.Random(11), 500)
    reordered = {**doc, "rules": list(reversed(doc["rules"]))}
    return compile_ruleset(doc), compile_ruleset(reordered)


def test_money_adds_up_and_order_does_not_matter(rulesets):
    ruleset, reordered = rulesets
    rng = random.Random(12)
    for _ in range(300):
        cart = random_cart(rng, 30)
        result = price(cart, ruleset, {}, NOW)
        lines = result["lines"]
        assert "search_truncated" not in result["trace"]
        assert sum(x["paid"] for x in lines) == result["total"]
        assert result["subtotal"] - result["total"] == sum(a["saving"] for a in result["trace"]["applied"])
        assert all(0 <= x["discount"] <= x["amount"] for x in lines)
        assert all(x["discount"] == x["item_discount"] + x["order_discount"] for x in lines)
        stackable = {r.id for r in ruleset.rules if r.stackable}
        units = [u for a in result["trace"]["applied"] if a["rule"] not in stackable for u in a["units"]]
        assert len(units) == len(set(units)), "a unit was used by two non-stackable rules"
        rule_ids = [a["rule"] for a in result["trace"]["applied"]]
        assert len(rule_ids) == len(set(rule_ids))
        assert price(cart, reordered, {}, NOW)["trace_hash"] == result["trace_hash"]


def test_at_most_one_rule_per_exclusivity_group(rulesets):
    ruleset, _ = rulesets
    group_of = {r.id: r.group for r in ruleset.rules}
    rng = random.Random(13)
    for _ in range(300):
        result = price(random_cart(rng, 30), ruleset, {}, NOW)
        groups = [group_of[a["rule"]] for a in result["trace"]["applied"] if group_of[a["rule"]]]
        assert len(groups) == len(set(groups))
