"""Pure domain logic: effective quote timelines, median per block and exact
block-weighted means.

Everything here works on *segments* (runs of blocks with an identical set of
active quotes), so the cost depends only on the number of quotes, never on
the width of a block interval (which may span more than a billion blocks).
"""

from __future__ import annotations

from bisect import bisect_right
from fractions import Fraction
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Quote = Dict  # keys: source, price, start_block, end_block


# ---------------------------------------------------------------------------
# Effective quote intervals
# ---------------------------------------------------------------------------


def build_source_intervals(quotes: Sequence[Quote]) -> List[Tuple[int, int, int]]:
    """Turn one source's quotes into disjoint effective (start, end, price).

    A quote is effective from its ``start_block`` until the earlier of its own
    ``end_block`` and the ``start_block`` of the same source's next quote.
    """
    ordered = sorted(quotes, key=lambda q: q["start_block"])
    intervals: List[Tuple[int, int, int]] = []
    for i, q in enumerate(ordered):
        next_start = ordered[i + 1]["start_block"] if i + 1 < len(ordered) else None
        effective_end = q["end_block"] if next_start is None else min(q["end_block"], next_start)
        if effective_end > q["start_block"]:
            intervals.append((q["start_block"], int(effective_end), int(q["price"])))
    return intervals


class SourceTimeline:
    """Piecewise-constant price series for a single quote source."""

    __slots__ = ("intervals", "starts")

    def __init__(self, intervals: Sequence[Tuple[int, int, int]]):
        self.intervals = list(intervals)
        self.starts = [iv[0] for iv in self.intervals]

    def price_at(self, block: int) -> Optional[int]:
        idx = bisect_right(self.starts, block) - 1
        if idx < 0:
            return None
        start, end, price = self.intervals[idx]
        return price if block < end else None

    def boundaries(self, start: int, end: int) -> List[int]:
        out: List[int] = []
        for iv_start, iv_end, _ in self.intervals:
            if iv_end <= start or iv_start >= end:
                continue
            out.append(max(iv_start, start))
            out.append(min(iv_end, end))
        return out


class Timeline:
    """All sources of one instrument."""

    __slots__ = ("sources",)

    def __init__(self, quotes: Iterable[Quote]):
        grouped: Dict[str, List[Quote]] = {}
        for q in quotes:
            grouped.setdefault(q["source"], []).append(q)
        self.sources = {
            src: SourceTimeline(build_source_intervals(qs)) for src, qs in grouped.items()
        }

    def prices_at(self, block: int) -> Tuple[int, ...]:
        values = [st.price_at(block) for st in self.sources.values()]
        return tuple(sorted(v for v in values if v is not None))

    def boundaries(self, start: int, end: int) -> List[int]:
        points = {start, end}
        for st in self.sources.values():
            points.update(st.boundaries(start, end))
        return sorted(points)

    def segments(self, start: int, end: int):
        points = self.boundaries(start, end)
        for left, right in zip(points, points[1:]):
            if left < right:
                yield left, right, self.prices_at(left)


# ---------------------------------------------------------------------------
# Median / mean
# ---------------------------------------------------------------------------


def median_price(prices: Sequence[int]) -> Fraction:
    """Median of 2 or 3 sorted prices; 2 routes average exactly."""
    n = len(prices)
    if n % 2 == 1:
        return Fraction(prices[n // 2])
    return Fraction(prices[n // 2 - 1] + prices[n // 2], 2)


def fmt_fraction(value: Fraction) -> str:
    """Exact decimal string when terminating, otherwise ``numerator/denominator``."""
    num, den = value.numerator, value.denominator
    if den == 1:
        return str(num)
    odd = den
    twos = fives = 0
    while odd % 2 == 0:
        odd //= 2
        twos += 1
    while odd % 5 == 0:
        odd //= 5
        fives += 1
    if odd != 1:
        return f"{num}/{den}"
    scale = max(twos, fives)
    scaled = num * (10**scale) // den
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled)).rjust(scale + 1, "0")
    return f"{sign}{digits[:-scale]}.{digits[-scale:]}" if scale else digits


# ---------------------------------------------------------------------------
# Fixing a window
# ---------------------------------------------------------------------------


class FixOutcome:
    __slots__ = ("ok", "block_count", "total", "mean", "first_gap_block")

    def __init__(self, ok, block_count=None, total=None, mean=None, first_gap_block=None):
        self.ok = ok
        self.block_count = block_count
        self.total = total
        self.mean = mean
        self.first_gap_block = first_gap_block


def compute_fix(timeline: Timeline, start_block: int, end_block: int) -> FixOutcome:
    """Exact block-equal-weight mean over the half-open window.

    The window is ``[start_block, end_block)``.  Any segment with fewer than
    two active quotes aborts the fixing and reports that segment's first block.
    """
    block_count = end_block - start_block
    total = Fraction(0)
    for left, right, prices in timeline.segments(start_block, end_block):
        if len(prices) < 2:
            return FixOutcome(False, first_gap_block=left)
        total += median_price(prices) * (right - left)
    mean = total / block_count
    return FixOutcome(True, block_count=block_count, total=total, mean=mean)


# ---------------------------------------------------------------------------
# Corrections / backfills against already fixed windows
# ---------------------------------------------------------------------------


def apply_quote_batch(existing: Sequence[Quote], submitted: Sequence[Quote]) -> List[Quote]:
    """Upsert submitted quotes by (source, start_block); return the new state."""
    merged: Dict[Tuple[str, int], Quote] = {
        (q["source"], int(q["start_block"])): dict(q) for q in existing
    }
    for q in submitted:
        merged[(q["source"], int(q["start_block"]))] = dict(q)
    return list(merged.values())


class Conflict:
    __slots__ = ("block", "kind")

    def __init__(self, block: int, kind: str):
        self.block = block
        self.kind = kind  # "gap" | "median"


def find_conflict(
    before: Timeline, after: Timeline, start_block: int, end_block: int
) -> Optional[Conflict]:
    """Earliest block in a fixed window whose median changes or which loses
    its two-quote minimum."""
    points = sorted(
        set(before.boundaries(start_block, end_block))
        | set(after.boundaries(start_block, end_block))
    )
    for left, right in zip(points, points[1:]):
        if left >= right:
            continue
        new_prices = after.prices_at(left)
        if len(new_prices) < 2:
            return Conflict(left, "gap")
        old_prices = before.prices_at(left)
        if len(old_prices) < 2:
            # Invariant: a fixed window always had >= 2 quotes.  Treat any
            # deviation as a conflict rather than crashing.
            return Conflict(left, "gap")
        if median_price(old_prices) != median_price(new_prices):
            return Conflict(left, "median")
    return None
