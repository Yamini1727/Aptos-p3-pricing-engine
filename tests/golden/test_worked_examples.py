"""Spec worked examples a-e and h. Examples f (replay) and g (concurrent claim)
need the DB and two replicas, so they live in tests/integration (P4/P5)."""

import json
import random
from datetime import datetime
from pathlib import Path

import pytest

from app.engine import compile_ruleset, price, spread
from tests.greedy import greedy_total

WORKED = Path(__file__).parent / "worked"
CASES = sorted(WORKED.glob("*.json"))


def load(name: str) -> dict:
    return json.loads((WORKED / name).read_text())


def run(case: dict) -> dict:
    ruleset = compile_ruleset(case["ruleset"])
    return price(case["cart"], ruleset, case["customer"], datetime.fromisoformat(case["now"]))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_worked_example(path):
    case = json.loads(path.read_text())
    expected = case["expected"]
    result = run(case)
    assert result["total"] == expected["total"]
    assert [a["rule"] for a in result["trace"]["applied"]] == expected["applied"]
    assert {r["rule"]: r["reason"] for r in result["trace"]["rejected"]} == expected["rejected"]
    if "line_discounts" in expected:
        assert [line["discount"] for line in result["lines"]] == expected["line_discounts"]
        assert [line["paid"] for line in result["lines"]] == expected["line_paid"]
    lines_total = sum(line["paid"] for line in result["lines"])
    assert lines_total == result["total"], "line amounts must add up to the total"


def test_h_trace_exact_shape():
    result = run(load("a_bxgy_vs_percent.json"))
    assert result["trace"] == {
        "applied": [{"rule": "Y", "units": ["shirt#1", "shirt#2"], "saving": 1600}],
        "rejected": [{"rule": "X", "reason": "worse_total"}],
        "version": 12,
    }


@pytest.mark.parametrize("name", ["c1_tie_priority.json", "c2_tie_rule_id.json"])
def test_c_same_result_1000_runs_any_input_order(name):
    case = load(name)
    rng = random.Random(42)
    hashes = set()
    for _ in range(1000):
        rules = case["ruleset"]["rules"][:]
        rng.shuffle(rules)
        shuffled = {**case, "ruleset": {**case["ruleset"], "rules": rules}}
        hashes.add(run(shuffled)["trace_hash"])
    assert len(hashes) == 1


def test_d_spread_largest_remainder_ties_to_last():
    assert spread(1000, [1000, 1000, 1000]) == [333, 333, 334]


def test_e_return_refunds_line_paid_amount():
    result = run(load("d_order_spread.json"))
    returned = result["lines"][2]
    assert returned["discount"] == 334
    assert returned["paid"] == 1000 - 334 == 666


@pytest.mark.parametrize(
    "path", [p for p in CASES if "greedy_total" in json.loads(p.read_text())], ids=lambda p: p.stem
)
def test_greedy_foil_is_wrong(path):
    case = json.loads(path.read_text())
    greedy = greedy_total(case["ruleset"], case["cart"])
    assert greedy == case["greedy_total"]
    assert greedy > case["expected"]["total"]
