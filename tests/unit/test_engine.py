"""Engine unit tests: one behaviour each, expected values worked out by hand."""

from datetime import datetime

import pytest

from app.engine import compile_ruleset, price
from app.engine.pricing import CartError, normalize_cart
from app.engine.rules import RuleSetError

NOW = datetime.fromisoformat("2026-12-08T12:00:00+05:30")
SHIRT = {"sku": "shirt", "category": "apparel", "unit_price": 2000}
CAP = {"sku": "cap", "category": "apparel", "unit_price": 1000}


def line(item: dict, qty: int) -> dict:
    return {**item, "qty": qty}


def run(rules: list, lines: list, customer: dict | None = None, **kw) -> dict:
    ruleset = compile_ruleset({"version": 1, "rules": rules})
    return price({"lines": lines}, ruleset, customer or {}, NOW, **kw)


def reasons(result: dict) -> dict:
    return {r["rule"]: r["reason"] for r in result["trace"]["rejected"]}


def applied(result: dict) -> list:
    return [a["rule"] for a in result["trace"]["applied"]]


def pct(rule_id, bp, match, **extra):
    return {"id": rule_id, "benefit": {"type": "percent_off", "bp": bp, "match": match}, **extra}


def bxgy(rule_id, buy, buy_qty, get, get_qty, **extra):
    benefit = {
        "type": "buy_x_get_y",
        "buy": {"match": buy, "qty": buy_qty},
        "get": {"match": get, "qty": get_qty},
    }
    return {"id": rule_id, "benefit": benefit, **extra}


# --- benefits -----------------------------------------------------------------


def test_percent_rounds_half_up_per_unit():
    # 50% of 999 = 499.5 -> saving 500, pays 499
    result = run(
        [pct("H", 5000, {"skus": ["pen"]})],
        [line({"sku": "pen", "category": "s", "unit_price": 999}, 1)],
    )
    assert result["total"] == 499


def test_fixed_off_never_below_zero():
    rule = {
        "id": "F",
        "benefit": {"type": "fixed_off", "amount": 3000, "match": {"skus": ["shirt"]}},
    }
    assert run([rule], [line(SHIRT, 2)])["total"] == 0


def test_category_match():
    # 10% on apparel: shirt 200 + cap 100 off -> 2700
    assert run([pct("C", 1000, {"categories": ["apparel"]})], [line(SHIRT, 1), line(CAP, 1)])["total"] == 2700


def test_bxgy_applies_as_many_times_as_units_allow():
    rule = bxgy("B", {"skus": ["shirt"]}, 1, {"skus": ["shirt"]}, 1)
    assert run([rule], [line(SHIRT, 4)])["total"] == 4000  # 2 applications
    assert run([rule], [line(SHIRT, 5)])["total"] == 6000  # still 2; 5th unit pays


def test_bxgy_free_unit_must_be_cheapest():
    # buy 1 get 1 on apparel: cap free (save 1000), not the shirt (would save 2000)
    rule = bxgy("B", {"categories": ["apparel"]}, 1, {"categories": ["apparel"]}, 1)
    assert run([rule], [line(SHIRT, 1), line(CAP, 1)])["total"] == 2000


def test_bundle_price_and_its_split_over_lines():
    # shirt+cap for 2500: saving 500 split 2000:1000 -> 333.3 / 166.7 -> 333 / 167
    rule = {
        "id": "BU",
        "benefit": {
            "type": "bundle_price",
            "items": [
                {"match": {"skus": ["shirt"]}, "qty": 1},
                {"match": {"skus": ["cap"]}, "qty": 1},
            ],
            "price": 2500,
        },
    }
    result = run([rule], [line(SHIRT, 1), line(CAP, 1)])
    assert result["total"] == 2500
    assert [x["item_discount"] for x in result["lines"]] == [333, 167]


def test_bundle_more_expensive_than_items_is_not_used():
    rule = {
        "id": "BU",
        "benefit": {
            "type": "bundle_price",
            "items": [{"match": {"skus": ["cap"]}, "qty": 1}],
            "price": 1500,
        },
    }
    result = run([rule], [line(CAP, 1)])
    assert result["total"] == 1000
    assert reasons(result) == {"BU": "no_matching_units"}


def test_optimal_mix_of_multi_unit_and_per_unit():
    # 3 shirts. X: buy 1 get 1 (save 2000). Y: 40% (800/unit).
    # Y only: 2400. X only: 2000. X + Y on the 3rd shirt: 2800 -> best, total 3200.
    rules = [
        bxgy("X", {"skus": ["shirt"]}, 1, {"skus": ["shirt"]}, 1),
        pct("Y", 4000, {"skus": ["shirt"]}),
    ]
    result = run(rules, [line(SHIRT, 3)])
    assert result["total"] == 3200
    assert result["trace"]["applied"] == [
        {"rule": "X", "units": ["shirt#1", "shirt#2"], "saving": 2000},
        {"rule": "Y", "units": ["shirt#3"], "saving": 800},
    ]


def test_order_percent_on_net_threshold_on_subtotal():
    # subtotal 4000, Y saves 1600 -> net 2400; order 10% of 2400 = 240 -> 2160
    rules = [
        pct("Y", 4000, {"skus": ["shirt"]}),
        {
            "id": "O",
            "benefit": {"type": "order_percent_off", "bp": 1000},
            "conditions": {"min_subtotal": 4000},
        },
    ]
    assert run(rules, [line(SHIRT, 2)])["total"] == 2160
    rules[1]["conditions"]["min_subtotal"] = 4001
    result = run(rules, [line(SHIRT, 2)])
    assert result["total"] == 2400
    assert reasons(result) == {"O": "threshold_not_met"}


def test_only_one_order_discount():
    rules = [
        {"id": "O1", "benefit": {"type": "order_fixed_off", "amount": 300}},
        {"id": "O2", "benefit": {"type": "order_fixed_off", "amount": 500}},
    ]
    result = run(rules, [line(SHIRT, 1)])
    assert result["total"] == 1500
    assert reasons(result) == {"O1": "worse_total"}


def test_exclusivity_across_item_and_order_rules():
    # same group: 10% on shirt (200) vs 500 off order -> order rule wins
    rules = [
        pct("I", 1000, {"skus": ["shirt"]}, exclusivity_group="G"),
        {
            "id": "O",
            "exclusivity_group": "G",
            "benefit": {"type": "order_fixed_off", "amount": 500},
        },
    ]
    result = run(rules, [line(SHIRT, 1)])
    assert result["total"] == 1500
    assert reasons(result) == {"I": "exclusive_with:O"}


def test_exclusive_group_with_no_winner_rejects_as_worse_total():
    # P and Q in group G, but the bigger ungrouped Z wins the only unit
    rules = [
        pct("P", 1000, {"skus": ["shirt"]}, exclusivity_group="G"),
        pct("Q", 1500, {"skus": ["shirt"]}, exclusivity_group="G"),
        pct("Z", 5000, {"skus": ["shirt"]}),
    ]
    result = run(rules, [line(SHIRT, 1)])
    assert result["total"] == 1000
    assert reasons(result) == {"P": "worse_total", "Q": "worse_total"}


# --- conditions and reasons ---------------------------------------------------


def test_nth_visit_in_month():
    rule = pct("V", 1000, {"skus": ["shirt"]}, conditions={"nth_visit_in_month": 3})
    assert run([rule], [line(SHIRT, 1)], {"visits_this_month": 2})["total"] == 1800
    assert reasons(run([rule], [line(SHIRT, 1)], {"visits_this_month": 3})) == {"V": "visit_condition_not_met"}
    assert reasons(run([rule], [line(SHIRT, 1)], {})) == {"V": "customer_state_unavailable"}


def test_once_per_30_days():
    rule = pct("L", 1000, {"skus": ["shirt"]}, conditions={"once_per_30_days": True})
    assert run([rule], [line(SHIRT, 1)], {"used_offers": []})["total"] == 1800
    assert reasons(run([rule], [line(SHIRT, 1)], {"used_offers": ["L"]})) == {"L": "limit_already_used"}
    assert reasons(run([rule], [line(SHIRT, 1)], {})) == {"L": "customer_state_unavailable"}


def test_active_window_is_half_open():
    window = {"active_from": "2026-12-01T00:00:00+05:30", "active_to": "2026-12-08T12:00:00+05:30"}
    result = run([pct("W", 1000, {"skus": ["shirt"]}, conditions=window)], [line(SHIRT, 1)])
    assert reasons(result) == {"W": "not_active"}  # NOW == active_to, so already ended


def test_bxgy_without_get_units_is_no_matching_units():
    result = run([bxgy("X", {"skus": ["shirt"]}, 2, {"skus": ["cap"]}, 1)], [line(SHIRT, 2)])
    assert reasons(result) == {"X": "no_matching_units"}


def test_rules_not_touching_the_cart_are_left_out_of_trace():
    result = run([pct("Other", 1000, {"skus": ["socks"]})], [line(SHIRT, 1)])
    assert result["trace"]["rejected"] == []


def test_empty_cart():
    assert run([pct("Y", 1000, {"skus": ["shirt"]})], [])["total"] == 0


# --- safety valve, validation -----------------------------------------------


def test_node_budget_truncates_and_flags():
    rules = [
        bxgy("X", {"skus": ["shirt"]}, 1, {"skus": ["shirt"]}, 1),
        pct("Y", 4000, {"skus": ["shirt"]}),
    ]
    # budget 2: the first leaf (Y on all, 3600) is found, then the search stops
    result = run(rules, [line(SHIRT, 3)], node_budget=2)
    assert result["trace"]["search_truncated"] is True
    assert result["total"] == 3600
    # budget 1: nothing searched; the answer is still valid (no discount)
    assert run(rules, [line(SHIRT, 3)], node_budget=1)["total"] == 6000
    # enough budget: the real optimum, no flag
    assert "search_truncated" not in run(rules, [line(SHIRT, 3)])["trace"]


@pytest.mark.parametrize(
    "rules",
    [
        [pct("A", 1000, {"skus": ["x"]}), pct("A", 500, {"skus": ["x"]})],  # duplicate id
        [pct("A", 10001, {"skus": ["x"]})],  # over 100%
        [pct("A", 1000, {})],  # empty match
        [{"id": "A", "benefit": {"type": "mystery"}}],
        [pct("A", 1000, {"skus": ["x"]}, conditions={"active_from": "2026-12-01T00:00:00"})],  # no tz
        [pct("A", 1000, {"skus": ["x"]}, conditions={"min_spend": 5})],  # unknown condition
        [pct("A", True, {"skus": ["x"]})],  # bool is not an int
        [{"id": "A", "stackable": True, "benefit": {"type": "order_fixed_off", "amount": 5}}],  # only %/fixed
        [pct("A", 1000, {"skus": ["x"]}, stackable=True, exclusivity_group="G")],  # stackable in a group
        [pct("A", 1000, {"skus": ["x"]}, stackable="yes")],  # not a bool
    ],
)
def test_bad_rule_sets_are_rejected_at_compile(rules):
    with pytest.raises(RuleSetError):
        compile_ruleset({"version": 1, "rules": rules})


def test_duplicate_sku_lines_are_merged():
    result = run([], [line(SHIRT, 1), line(CAP, 1), line(SHIRT, 2)])
    assert [(x["sku"], x["qty"]) for x in result["lines"]] == [("shirt", 3), ("cap", 1)]
    assert result["total"] == 7000


def test_duplicate_sku_with_different_price_is_rejected():
    with pytest.raises(CartError):
        run([], [line(SHIRT, 1), line({**SHIRT, "unit_price": 1500}, 1)])


@pytest.mark.parametrize(
    "lines",
    [
        [{**SHIRT, "sku": f"s{i}", "qty": 1} for i in range(201)],  # too many lines
        [line(SHIRT, 501)],  # too many units on one line
        [{**SHIRT, "sku": f"s{i}", "qty": 100} for i in range(6)],  # too many units in the cart
        [line({**SHIRT, "unit_price": 10**9 + 1}, 1)],  # price too big to store safely
        [line({**SHIRT, "sku": "a\x00"}, 1)],  # NUL can't be stored
        [line({**SHIRT, "category": ""}, 1)],  # empty category
    ],
)
def test_cart_limits_are_enforced(lines):
    with pytest.raises(CartError):
        run([], lines)


def test_normalized_cart_merges_lines_and_drops_extras():
    cart = {"lines": [{**line(SHIRT, 1), "note": "x"}, line(CAP, 1), line(SHIRT, 2)], "extra": 1}
    assert normalize_cart(cart) == {"lines": [line(SHIRT, 3), line(CAP, 1)]}


def test_huge_multi_unit_rule_is_cut_off_and_flagged():
    # buy 5 get 5 on a 30-SKU category: millions of ways to fill the slots -> pattern budget
    items = [{"sku": f"s{i:02d}", "category": "c", "unit_price": 100 + i, "qty": 10} for i in range(30)]
    rule = bxgy("X", {"categories": ["c"]}, 5, {"categories": ["c"]}, 5)
    result = run([rule], items)
    assert result["trace"]["search_truncated"] is True
    assert sum(x["paid"] for x in result["lines"]) == result["total"]  # still a valid price
