"""Spec worked examples: checks beyond total/trace (those are in test_goldens.py).
Examples f (replay) and g (concurrent claim) need the DB and two replicas, so they
live in tests/integration (P4/P5)."""

import json
import random
from datetime import datetime
from pathlib import Path

import pytest

from app.engine import compile_ruleset, price, spread

WORKED = Path(__file__).parent / "worked"


def load(name: str) -> dict:
    return json.loads((WORKED / name).read_text())


def run(case: dict) -> dict:
    ruleset = compile_ruleset(case["ruleset"])
    return price(case["cart"], ruleset, case["customer"], datetime.fromisoformat(case["now"]))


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
