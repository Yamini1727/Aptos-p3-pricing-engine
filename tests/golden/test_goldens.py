"""The 40-cart golden pack (worked examples + hand-computed pack), checked three ways:
engine == hand-computed expectation; oracle agrees (where it applies); greedy is wrong
on the greedy-wrong carts."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.engine import compile_ruleset, price
from tests.greedy import greedy_total
from tests.oracle import oracle

HERE = Path(__file__).parent
CASES = sorted(HERE.glob("worked/*.json")) + sorted(HERE.glob("pack/*.json"))
GREEDY_WRONG = [p for p in CASES if "greedy_total" in json.loads(p.read_text())]


def run(case: dict) -> dict:
    ruleset = compile_ruleset(case["ruleset"])
    return price(case["cart"], ruleset, case["customer"], datetime.fromisoformat(case["now"]))


def test_pack_size():
    assert len(CASES) == 40
    assert len(GREEDY_WRONG) == 8


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_golden(path):
    case = json.loads(path.read_text())
    expected = case["expected"]
    result = run(case)
    assert result["total"] == expected["total"]
    assert [a["rule"] for a in result["trace"]["applied"]] == expected["applied"]
    assert {r["rule"]: r["reason"] for r in result["trace"]["rejected"]} == expected["rejected"]
    if "line_discounts" in expected:
        assert [line["discount"] for line in result["lines"]] == expected["line_discounts"]
        assert [line["paid"] for line in result["lines"]] == expected["line_paid"]
    assert sum(line["paid"] for line in result["lines"]) == result["total"]


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_golden_agrees_with_oracle(path):
    case = json.loads(path.read_text())
    if case["customer"] or any(
        set(r.get("conditions", {})) - {"min_subtotal"} for r in case["ruleset"]["rules"]
    ):
        pytest.skip("oracle does not model customer or time conditions")
    assert oracle(case["ruleset"], case["cart"])["total"] == case["expected"]["total"]


@pytest.mark.parametrize("path", GREEDY_WRONG, ids=lambda p: p.stem)
def test_greedy_foil_is_wrong(path):
    case = json.loads(path.read_text())
    greedy = greedy_total(case["ruleset"], case["cart"])
    assert greedy == case["greedy_total"]
    assert greedy > case["expected"]["total"]
