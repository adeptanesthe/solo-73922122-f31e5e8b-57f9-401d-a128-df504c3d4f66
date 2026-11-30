"""Request / response schemas for the offline index-fixing API.

Block numbers are arbitrary non-negative integers; Python's unbounded ints
are used throughout and SQLite stores them as 64-bit signed values, whose
range comfortably covers "more than a billion blocks" (and the API validates
against SQLite's limits so an overflow can never surface as a 500).
"""

from __future__ import annotations

from enum import Enum
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SQLITE_MAX_INT = 2**63 - 1


class Source(str, Enum):
    A = "A"
    B = "B"
    C = "C"


class QuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source = Field(..., description="Quote source: A, B or C")
    price: int = Field(..., ge=0, le=SQLITE_MAX_INT, description="Integer price")
    start_block: int = Field(..., ge=0, le=SQLITE_MAX_INT, description="First block the quote is effective")
    end_block: int = Field(..., ge=0, le=SQLITE_MAX_INT, description="Exclusive end block (expiry boundary)")

    @field_validator("end_block")
    @classmethod
    def _end_after_start(cls, v: int, info) -> int:
        start = info.data.get("start_block")
        if start is not None and v <= start:
            raise ValueError("end_block must be greater than start_block")
        return v


class FixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument: str = Field(..., min_length=1, max_length=64, description="Single instrument id")
    start_block: int = Field(..., ge=0, le=SQLITE_MAX_INT, description="Fixing window start (inclusive)")
    end_block: int = Field(..., ge=0, le=SQLITE_MAX_INT, description="Fixing window end (exclusive)")
    quotes: List[QuoteIn] = Field(
        default_factory=list,
        max_length=9,
        description=(
            "Quotes to upsert before fixing; may be empty to fix from stored "
            "quotes.  A source may appear more than once with different "
            "start blocks (successive quotes); the same (source, start_block) "
            "may appear only once."
        ),
    )

    @field_validator("end_block")
    @classmethod
    def _end_after_start(cls, v: int, info) -> int:
        start = info.data.get("start_block")
        if start is not None and v <= start:
            raise ValueError("end_block must be greater than start_block")
        return v

    @field_validator("quotes")
    @classmethod
    def _unique_routes(cls, v: List[QuoteIn]) -> List[QuoteIn]:
        """A source may have several successive quotes in one payload (its
        next quote cuts the previous one), but one (source, start_block)
        route can appear only once."""
        seen = set()
        for q in v:
            route = (q.source, q.start_block)
            if route in seen:
                raise ValueError(
                    f"duplicate quote for source {q.source.value} at block {q.start_block}"
                )
            seen.add(route)
        return v

    @model_validator(mode="after")
    def _quotes_cover_window(self) -> "FixRequest":
        for q in self.quotes:
            if q.start_block >= self.end_block or q.end_block <= self.start_block:
                raise ValueError(
                    f"quote for source {q.source.value} "
                    f"[{q.start_block}, {q.end_block}) does not overlap the "
                    f"fixing window [{self.start_block}, {self.end_block})"
                )
        return self


class QuoteOut(BaseModel):
    source: str
    price: int
    start_block: int
    end_block: int


class FixOut(BaseModel):
    """Receipt for a fixing request.

    ``arithmetic_mean`` is the exact block-equal-weight mean.  It is a plain
    decimal string for terminating values and ``numerator/denominator`` for
    repeating ones; ``mean_numerator`` / ``mean_denominator`` always give the
    exact rational, and ``total_numerator`` / ``total_denominator`` the exact
    sum over all blocks.
    """

    instrument: str
    fix_id: Optional[str] = None
    receipt_id: Optional[str] = None
    status: Literal["fixed", "rejected"]
    start_block: int
    end_block: int
    block_count: Optional[int] = None
    arithmetic_mean: Optional[str] = None
    mean_numerator: Optional[str] = None
    mean_denominator: Optional[str] = None
    total_numerator: Optional[str] = None
    total_denominator: Optional[str] = None
    first_gap_block: Optional[int] = None
    first_rejected_block: Optional[int] = None
    reason: Optional[str] = None
    quotes: List[QuoteOut] = Field(default_factory=list)
    idempotent_replay: bool = False


class QuoteUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument: str = Field(..., min_length=1, max_length=64)
    quotes: List[QuoteIn] = Field(..., min_length=1, max_length=9, description="Quotes to backfill or correct")

    @field_validator("quotes")
    @classmethod
    def _unique_routes(cls, v: List[QuoteIn]) -> List[QuoteIn]:
        seen = set()
        for q in v:
            route = (q.source, q.start_block)
            if route in seen:
                raise ValueError(
                    f"duplicate quote for source {q.source.value} at block {q.start_block}"
                )
            seen.add(route)
        return v


class QuoteUpdateOut(BaseModel):
    instrument: str
    status: Literal["accepted", "rejected"]
    accepted: List[QuoteOut] = Field(default_factory=list)
    stored_quotes: List[QuoteOut] = Field(default_factory=list)
    first_rejected_block: Optional[int] = None
    reason: Optional[str] = None
