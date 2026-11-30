"""SQLite persistence and the transactional use cases.

Both mutating operations (quote upsert and fixing) acquire SQLite's write
lock with ``BEGIN IMMEDIATE`` before reading any state, so concurrent fixes
and quote updates are serialized and the observable result is always
equivalent to some sequential order.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

from . import core

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    instrument  TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    start_block INTEGER NOT NULL,
    end_block   INTEGER NOT NULL,
    price       INTEGER NOT NULL,
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (instrument, source, start_block)
);

CREATE TABLE IF NOT EXISTS fixes (
    fix_id      TEXT PRIMARY KEY,
    receipt_id  TEXT NOT NULL UNIQUE,
    instrument  TEXT NOT NULL,
    start_block INTEGER NOT NULL,
    end_block   INTEGER NOT NULL,
    block_count INTEGER NOT NULL,
    total_num   TEXT NOT NULL,
    total_den   TEXT NOT NULL,
    mean_num    TEXT NOT NULL,
    mean_den    TEXT NOT NULL,
    mean_text   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (instrument, start_block, end_block)
);

CREATE TABLE IF NOT EXISTS fix_quotes (
    fix_id      TEXT NOT NULL REFERENCES fixes(fix_id),
    source      TEXT NOT NULL,
    price       INTEGER NOT NULL,
    start_block INTEGER NOT NULL,
    end_block   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fixes_instrument ON fixes(instrument);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(path: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


_DB_PATH = os.environ.get("FIXING_DB_PATH", "/data/fixing.db")


def set_db_path(path: str) -> None:
    global _DB_PATH
    _DB_PATH = path


class _connection_scope:
    """Context manager yielding a fresh connection (safe for the thread pool)."""

    def __enter__(self) -> sqlite3.Connection:
        self.conn = connect(_DB_PATH)
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.conn.close()
        return False


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _row_to_quote(row: sqlite3.Row) -> Dict:
    return {
        "source": row["source"],
        "price": int(row["price"]),
        "start_block": int(row["start_block"]),
        "end_block": int(row["end_block"]),
    }


def _load_quotes(conn: sqlite3.Connection, instrument: str) -> List[Dict]:
    rows = conn.execute(
        "SELECT source, price, start_block, end_block FROM quotes"
        " WHERE instrument = ? ORDER BY source, start_block",
        (instrument,),
    ).fetchall()
    return [_row_to_quote(r) for r in rows]


def _load_fixes(conn: sqlite3.Connection, instrument: str) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM fixes WHERE instrument = ? ORDER BY start_block, end_block",
        (instrument,),
    ).fetchall()


def _load_fix_by_window(
    conn: sqlite3.Connection, instrument: str, start_block: int, end_block: int
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM fixes WHERE instrument = ? AND start_block = ? AND end_block = ?",
        (instrument, start_block, end_block),
    ).fetchone()


def _fix_quotes(conn: sqlite3.Connection, fix_id: str) -> List[Dict]:
    rows = conn.execute(
        "SELECT source, price, start_block, end_block FROM fix_quotes"
        " WHERE fix_id = ? ORDER BY source, start_block",
        (fix_id,),
    ).fetchall()
    return [_row_to_quote(r) for r in rows]


def _quote_out(q: Dict):
    from .models import QuoteOut

    return QuoteOut(
        source=q["source"],
        price=int(q["price"]),
        start_block=int(q["start_block"]),
        end_block=int(q["end_block"]),
    )


def _quote_outs(quotes: Sequence[Dict]):
    return [_quote_out(q) for q in quotes]


# ---------------------------------------------------------------------------
# Validation against already fixed windows
# ---------------------------------------------------------------------------


def _find_any_conflict(
    current: Sequence[Dict],
    proposed: Sequence[Dict],
    fixes: Sequence[sqlite3.Row],
) -> Optional[core.Conflict]:
    """Earliest conflict over every already-fixed window of the instrument."""
    before = core.Timeline(current)
    after = core.Timeline(core.apply_quote_batch(current, proposed))
    earliest: Optional[core.Conflict] = None
    for fix in fixes:
        conflict = core.find_conflict(
            before, after, int(fix["start_block"]), int(fix["end_block"])
        )
        if conflict is not None and (earliest is None or conflict.block < earliest.block):
            earliest = conflict
    return earliest


def _conflict_reason(kind: str) -> str:
    return (
        "would create a quote gap inside an already fixed window"
        if kind == "gap"
        else "would change the median price of an already fixed window"
    )


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _upsert_quotes(conn: sqlite3.Connection, instrument: str, quotes: Sequence[Dict]) -> None:
    stamp = utcnow()
    conn.executemany(
        "INSERT INTO quotes (instrument, source, start_block, end_block, price, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (instrument, source, start_block) DO UPDATE SET"
        "   end_block = excluded.end_block, price = excluded.price,"
        "   updated_at = excluded.updated_at",
        [
            (
                instrument,
                q["source"],
                int(q["start_block"]),
                int(q["end_block"]),
                int(q["price"]),
                stamp,
            )
            for q in quotes
        ],
    )


def _store_fix(
    conn: sqlite3.Connection,
    instrument: str,
    start_block: int,
    end_block: int,
    outcome: core.FixOutcome,
    snapshot: Sequence[Dict],
) -> sqlite3.Row:
    fix_id = f"FX-{uuid.uuid4().hex}"
    receipt_id = f"RC-{uuid.uuid4().hex}"
    conn.execute(
        "INSERT INTO fixes (fix_id, receipt_id, instrument, start_block, end_block,"
        " block_count, total_num, total_den, mean_num, mean_den, mean_text, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            fix_id,
            receipt_id,
            instrument,
            start_block,
            end_block,
            outcome.block_count,
            str(outcome.total.numerator),
            str(outcome.total.denominator),
            str(outcome.mean.numerator),
            str(outcome.mean.denominator),
            core.fmt_fraction(outcome.mean),
            utcnow(),
        ),
    )
    conn.executemany(
        "INSERT INTO fix_quotes (fix_id, source, price, start_block, end_block)"
        " VALUES (?, ?, ?, ?, ?)",
        [
            (fix_id, q["source"], int(q["price"]), int(q["start_block"]), int(q["end_block"]))
            for q in snapshot
        ],
    )
    return conn.execute("SELECT * FROM fixes WHERE fix_id = ?", (fix_id,)).fetchone()


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


def _fix_response(row: sqlite3.Row, quotes: Sequence[Dict], replay: bool) -> Dict:
    return {
        "instrument": row["instrument"],
        "fix_id": row["fix_id"],
        "receipt_id": row["receipt_id"],
        "status": "fixed",
        "start_block": int(row["start_block"]),
        "end_block": int(row["end_block"]),
        "block_count": int(row["block_count"]),
        "arithmetic_mean": row["mean_text"],
        "mean_numerator": row["mean_num"],
        "mean_denominator": row["mean_den"],
        "total_numerator": row["total_num"],
        "total_denominator": row["total_den"],
        "first_gap_block": None,
        "first_rejected_block": None,
        "reason": None,
        "quotes": _quote_outs(quotes),
        "idempotent_replay": replay,
    }


def _rejected_fix_response(
    instrument: str,
    start_block: int,
    end_block: int,
    *,
    gap: Optional[int] = None,
    conflict: Optional[core.Conflict] = None,
    existing: Optional[sqlite3.Row] = None,
    quotes: Sequence[Dict] = (),
) -> Dict:
    if conflict is not None:
        reason = _conflict_reason(conflict.kind)
    elif gap is not None:
        reason = "fewer than two effective quotes at this block"
    else:  # pragma: no cover - defensive
        reason = "rejected"
    return {
        "instrument": instrument,
        "fix_id": existing["fix_id"] if existing is not None else None,
        "receipt_id": existing["receipt_id"] if existing is not None else None,
        "status": "rejected",
        "start_block": start_block,
        "end_block": end_block,
        "block_count": None,
        "arithmetic_mean": None,
        "mean_numerator": None,
        "mean_denominator": None,
        "total_numerator": None,
        "total_denominator": None,
        "first_gap_block": gap,
        "first_rejected_block": conflict.block if conflict is not None else None,
        "reason": reason,
        "quotes": _quote_outs(quotes),
        "idempotent_replay": False,
    }


# ---------------------------------------------------------------------------
# Use cases
# ---------------------------------------------------------------------------


def update_quotes(instrument: str, quotes: Sequence[Dict]) -> Dict:
    """Backfill/correction.  Atomically rejected if it would alter any block
    of an already fixed window (different median) or create a quote gap."""
    with _connection_scope() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = _load_quotes(conn, instrument)
            proposed = [dict(q) for q in quotes]
            conflict = _find_any_conflict(
                current, proposed, _load_fixes(conn, instrument)
            )
            if conflict is not None:
                stored = _load_quotes(conn, instrument)
                conn.execute("ROLLBACK")
                return {
                    "instrument": instrument,
                    "status": "rejected",
                    "accepted": [],
                    "first_rejected_block": conflict.block,
                    "reason": _conflict_reason(conflict.kind),
                    "stored_quotes": _quote_outs(stored),
                }
            _upsert_quotes(conn, instrument, proposed)
            merged = core.apply_quote_batch(current, proposed)
            conn.execute("COMMIT")
            merged.sort(key=lambda q: (q["source"], int(q["start_block"])))
            return {
                "instrument": instrument,
                "status": "accepted",
                "accepted": _quote_outs(merged),
                "first_rejected_block": None,
                "reason": None,
                "stored_quotes": _quote_outs(merged),
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise


def create_fix(
    instrument: str,
    start_block: int,
    end_block: int,
    quotes: Optional[Sequence[Dict]],
) -> Dict:
    """Fix a half-open window, atomically upserting any submitted quotes.

    * Same window already fixed -> original receipt (``idempotent_replay``).
    * Submitted quotes would change any already-fixed window -> whole request
      rejected at the first affected block; stored quotes stay untouched.
    * Window contains a block with fewer than two effective quotes -> rejected
      with ``first_gap_block``; quotes from this request are rolled back.
    """
    with _connection_scope() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            return _create_fix_locked(conn, instrument, start_block, end_block, quotes)
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _create_fix_locked(
    conn: sqlite3.Connection,
    instrument: str,
    start_block: int,
    end_block: int,
    quotes: Optional[Sequence[Dict]],
) -> Dict:
    current = _load_quotes(conn, instrument)
    proposed = [dict(q) for q in (quotes or [])]
    existing = _load_fix_by_window(conn, instrument, start_block, end_block)

    # 1. Any submitted quote data must not disturb an existing fix.
    if proposed:
        conflict = _find_any_conflict(current, proposed, _load_fixes(conn, instrument))
        if conflict is not None:
            conn.execute("ROLLBACK")
            return _rejected_fix_response(
                instrument,
                start_block,
                end_block,
                conflict=conflict,
                existing=existing,
                quotes=_fix_quotes(conn, existing["fix_id"]) if existing else [],
            )

    # 2. Same window resubmitted: original receipt, still accept harmless quotes.
    if existing is not None:
        if proposed:
            _upsert_quotes(conn, instrument, proposed)
        snapshot = _fix_quotes(conn, existing["fix_id"])
        conn.execute("COMMIT")
        return _fix_response(existing, snapshot, replay=True)

    # 3. New window: compute from stored quotes plus this request's quotes.
    state = core.apply_quote_batch(current, proposed) if proposed else list(current)
    outcome = core.compute_fix(core.Timeline(state), start_block, end_block)
    if not outcome.ok:
        conn.execute("ROLLBACK")
        return _rejected_fix_response(
            instrument, start_block, end_block, gap=outcome.first_gap_block
        )

    if proposed:
        _upsert_quotes(conn, instrument, proposed)
    state.sort(key=lambda q: (q["source"], int(q["start_block"])))
    row = _store_fix(conn, instrument, start_block, end_block, outcome, state)
    conn.execute("COMMIT")
    return _fix_response(row, state, replay=False)


def list_quotes(instrument: str) -> List[Dict]:
    with _connection_scope() as conn:
        return _load_quotes(conn, instrument)


def get_fix(fix_id: str) -> Optional[Dict]:
    with _connection_scope() as conn:
        row = conn.execute("SELECT * FROM fixes WHERE fix_id = ?", (fix_id,)).fetchone()
        if row is None:
            return None
        return _fix_response(row, _fix_quotes(conn, fix_id), replay=False)
