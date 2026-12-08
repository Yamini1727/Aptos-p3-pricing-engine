"""Differential test: the fast engine must agree with the brute-force oracle."""

from hypothesis import given

from app.engine import compile_ruleset, price
from tests.oracle import oracle
from tests.property.strategies import cart_st, customer_st, now_st, ruleset_st


@given(ruleset=ruleset_st(), cart=cart_st(), customer=customer_st, now=now_st)
def test_engine_matches_oracle(ruleset, cart, customer, now):
    result = price(cart, compile_ruleset(ruleset), customer, now)
    expected = oracle(ruleset, cart, customer, now)
    assert "search_truncated" not in result["trace"]
    assert result["total"] == expected["total"]
    assert {a["rule"]: a["saving"] for a in result["trace"]["applied"]} == expected["savings"]
