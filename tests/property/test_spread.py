"""Property tests for the exact-sum spread of an order discount over lines (Level 3)."""

from hypothesis import assume, given
from hypothesis import strategies as st

from app.engine import spread

amounts_st = st.lists(st.integers(0, 10**7), min_size=1, max_size=40)


@st.composite
def case_st(draw):
    amounts = draw(amounts_st)
    assume(sum(amounts) > 0)
    return draw(st.integers(0, sum(amounts))), amounts


@given(case_st())
def test_sum_is_exact(case):
    discount, amounts = case
    assert sum(spread(discount, amounts)) == discount


@given(case_st())
def test_each_share_between_zero_and_its_line(case):
    discount, amounts = case
    assert all(0 <= s <= a for s, a in zip(spread(discount, amounts), amounts, strict=True))


@given(case_st())
def test_each_share_within_one_unit_of_exact(case):
    discount, amounts = case
    total = sum(amounts)
    for share, amount in zip(spread(discount, amounts), amounts, strict=True):
        # |share - discount*amount/total| < 1, in integers
        assert abs(share * total - discount * amount) < total


@given(case_st())
def test_equal_lines_extra_unit_goes_to_the_later_line(case):
    discount, amounts = case
    shares = spread(discount, amounts)
    for i in range(len(amounts)):
        for j in range(i + 1, len(amounts)):
            if amounts[i] == amounts[j]:
                assert shares[i] <= shares[j] <= shares[i] + 1


@given(case_st())
def test_deterministic(case):
    discount, amounts = case
    assert spread(discount, amounts) == spread(discount, list(amounts))


@given(amounts_st, st.integers(1, 100))
def test_more_than_the_lines_is_refused(amounts, extra):
    try:
        spread(sum(amounts) + extra, amounts)
    except ValueError:
        return
    raise AssertionError("expected ValueError")
