"""Differential test: the fast engine must agree with the brute-force oracle."""

from datetime import datetime

from hypothesis import given

from app.engine import compile_ruleset, price
from tests.oracle import oracle
from tests.property.strategies import cart_st, ruleset_st

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")


@given(ruleset=ruleset_st(), cart=cart_st())
def test_engine_matches_oracle(ruleset, cart):
    result = price(cart, compile_ruleset(ruleset), {}, NOW)
    expected = oracle(ruleset, cart)
    assert "search_truncated" not in result["trace"]
    assert result["total"] == expected["total"]
    assert {a["rule"]: a["saving"] for a in result["trace"]["applied"]} == expected["savings"]
