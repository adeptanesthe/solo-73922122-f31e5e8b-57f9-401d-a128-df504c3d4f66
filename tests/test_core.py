from fractions import Fraction

import pytest

from app import core


def test_two_routes_average_and_three_routes_median():
    two = core.Timeline(
        [
            {"source": "A", "price": 100, "start_block": 0, "end_block": 10},
            {"source": "B", "price": 201, "start_block": 0, "end_block": 10},
        ]
    )
    out = core.compute_fix(two, 0, 10)
    assert out.ok and out.mean == Fraction(301, 2)
    assert core.fmt_fraction(out.mean) == "150.5"

    three = core.Timeline(
        [
            {"source": "A", "price": 10, "start_block": 0, "end_block": 10},
            {"source": "B", "price": 20, "start_block": 0, "end_block": 10},
            {"source": "C", "price": 100, "start_block": 0, "end_block": 10},
        ]
    )
    assert core.compute_fix(three, 0, 10).mean == 20


def test_same_source_next_quote_cuts_previous():
    quotes = [
        {"source": "A", "price": 100, "start_block": 0, "end_block": 100},
        {"source": "A", "price": 300, "start_block": 5, "end_block": 100},
        {"source": "B", "price": 0, "start_block": 0, "end_block": 100},
    ]
    # A: 0..5 = 100, 5..100 = 300; B = 0 throughout.
    out = core.compute_fix(core.Timeline(quotes), 0, 10)
    assert out.mean == Fraction((100 + 0) * 5 + (300 + 0) * 5, 2 * 10)


def test_earlier_boundary_wins_expiry_before_next_quote():
    quotes = [
        {"source": "A", "price": 100, "start_block": 0, "end_block": 4},
        {"source": "A", "price": 300, "start_block": 8, "end_block": 100},
        {"source": "B", "price": 0, "start_block": 0, "end_block": 100},
    ]
    tl = core.Timeline(quotes)
    assert tl.prices_at(3) == (0, 100)
    assert tl.prices_at(4) == (0,)
    assert tl.prices_at(8) == (0, 300)
    # A expires at 4, so 4..8 has only B: gap reported at 4, not 8.
    out = core.compute_fix(tl, 0, 10)
    assert not out.ok and out.first_gap_block == 4


def test_first_gap_block_is_earliest_short_segment():
    quotes = [
        {"source": "A", "price": 1, "start_block": 0, "end_block": 20},
        {"source": "B", "price": 2, "start_block": 0, "end_block": 7},
        {"source": "B", "price": 3, "start_block": 12, "end_block": 20},
    ]
    out = core.compute_fix(core.Timeline(quotes), 0, 20)
    assert not out.ok and out.first_gap_block == 7


def test_billion_block_window_is_exact_and_cheap():
    start = 10**12
    end = start + 10**9 + 7
    quotes = [
        {"source": "A", "price": 7, "start_block": start, "end_block": end},
        {"source": "B", "price": 10, "start_block": start, "end_block": end},
        {"source": "C", "price": 8, "start_block": start, "end_block": end},
    ]
    out = core.compute_fix(core.Timeline(quotes), start, end)
    assert out.ok
    assert out.block_count == 10**9 + 7
    assert out.mean == 8
    # Only 2 boundaries (start, end) -> constant work regardless of width.


def test_find_conflict_reports_earliest_affected_block():
    before = core.Timeline(
        [
            {"source": "A", "price": 10, "start_block": 0, "end_block": 100},
            {"source": "B", "price": 20, "start_block": 0, "end_block": 100},
        ]
    )
    after = core.Timeline(
        [
            {"source": "A", "price": 10, "start_block": 0, "end_block": 100},
            {"source": "B", "price": 20, "start_block": 0, "end_block": 55},
            {"source": "B", "price": 30, "start_block": 55, "end_block": 100},
        ]
    )
    conflict = core.find_conflict(before, after, 0, 100)
    assert conflict is not None
    assert (conflict.block, conflict.kind) == (55, "median")

    gap_after = core.Timeline(
        [
            {"source": "A", "price": 10, "start_block": 0, "end_block": 100},
            {"source": "B", "price": 20, "start_block": 0, "end_block": 30},
        ]
    )
    conflict = core.find_conflict(before, gap_after, 0, 100)
    assert (conflict.block, conflict.kind) == (30, "gap")


@pytest.mark.parametrize(
    "value,text",
    [
        (Fraction(3, 1), "3"),
        (Fraction(1, 2), "0.5"),
        (Fraction(301, 2), "150.5"),
        (Fraction(1, 3), "1/3"),
        (Fraction(100, 4), "25"),
    ],
)
def test_fmt_fraction(value, text):
    assert core.fmt_fraction(value) == text
