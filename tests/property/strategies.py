"""Hypothesis strategies: tiny carts and rule sets that the brute-force oracle can handle."""

from hypothesis import strategies as st

POOL = [("a", "x"), ("b", "x"), ("c", "y")]  # (sku, category): a and b share a category
MAX_UNITS = 5

match_st = st.one_of(
    st.lists(st.sampled_from(["a", "b", "c"]), min_size=1, max_size=2, unique=True).map(
        lambda s: {"skus": s}
    ),
    st.sampled_from(["x", "y"]).map(lambda c: {"categories": [c]}),
)
bp_st = st.one_of(st.sampled_from([1, 2500, 3333, 5000, 10000]), st.integers(1, 10000))
amount_st = st.integers(1, 30)


@st.composite
def benefit_st(draw):
    kind = draw(
        st.sampled_from(["percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "order"])
    )
    if kind == "percent_off":
        return {"type": kind, "bp": draw(bp_st), "match": draw(match_st)}
    if kind == "fixed_off":
        return {"type": kind, "amount": draw(amount_st), "match": draw(match_st)}
    if kind == "buy_x_get_y":
        return {
            "type": kind,
            "buy": {"match": draw(match_st), "qty": draw(st.integers(1, 2))},
            "get": {"match": draw(match_st), "qty": 1},
        }
    if kind == "bundle_price":
        items = draw(
            st.lists(
                st.builds(lambda m, q: {"match": m, "qty": q}, match_st, st.integers(1, 2)),
                min_size=1,
                max_size=2,
            )
        )
        return {"type": kind, "items": items, "price": draw(st.integers(0, 60))}
    if draw(st.booleans()):
        return {"type": "order_percent_off", "bp": draw(bp_st)}
    return {"type": "order_fixed_off", "amount": draw(amount_st)}


@st.composite
def ruleset_st(draw):
    rules = []
    for n in range(draw(st.integers(1, 4))):
        rule = {"id": f"R{n}", "priority": draw(st.integers(0, 2)), "benefit": draw(benefit_st())}
        group = draw(st.sampled_from([None, None, "G", "H"]))
        if group:
            rule["exclusivity_group"] = group
        if rule["benefit"]["type"].startswith("order_"):
            rule["conditions"] = {"min_subtotal": draw(st.integers(0, 60))}
        rules.append(rule)
    return {"version": 1, "rules": rules}


@st.composite
def cart_st(draw):
    chosen = draw(st.lists(st.sampled_from(POOL), min_size=1, max_size=3, unique=True))
    lines, units = [], 0
    for sku, category in chosen:
        qty = draw(st.integers(1, max(1, min(3, MAX_UNITS - units))))
        if units + qty > MAX_UNITS:
            break
        units += qty
        price = draw(st.one_of(st.integers(0, 40), st.sampled_from([10, 20, 30])))
        lines.append({"sku": sku, "category": category, "unit_price": price, "qty": qty})
    return {"lines": lines}
