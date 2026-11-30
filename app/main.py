"""FastAPI application: offline single-instrument fixing API."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import List

from fastapi import FastAPI, HTTPException

from . import storage
from .models import FixOut, FixRequest, QuoteOut, QuoteUpdateIn, QuoteUpdateOut


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Resolve the DB path lazily so environment changes (and test overrides)
    # applied after import are honoured exactly once at startup.
    storage.set_db_path(os.environ.get("FIXING_DB_PATH", "/data/fixing.db"))
    storage.init_db(storage._DB_PATH)
    yield


app = FastAPI(
    title="Block Fixing API",
    version="1.0.0",
    description=(
        "Offline single-instrument fixing API. Quote routes fill integer "
        "prices over block ranges; a fixing returns the exact block-equal "
        "weighted mean of the per-block median price. All block arithmetic "
        "is segment-based, so intervals of more than a billion blocks cost "
        "the same as a single-block interval."
    ),
    lifespan=lifespan,
)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.post("/v1/fix", response_model=FixOut)
def post_fix(request: FixRequest) -> FixOut:
    result = storage.create_fix(
        request.instrument,
        request.start_block,
        request.end_block,
        [q.model_dump() for q in request.quotes],
    )
    return FixOut(**result)


@app.post("/v1/fix/{instrument}/quotes", response_model=QuoteUpdateOut)
def post_quotes(instrument: str, request: QuoteUpdateIn) -> QuoteUpdateOut:
    if instrument != request.instrument:
        raise HTTPException(
            status_code=400,
            detail="instrument in path and body must match",
        )
    result = storage.update_quotes(instrument, [q.model_dump() for q in request.quotes])
    return QuoteUpdateOut(**result)


@app.get("/v1/fix/{instrument}/quotes", response_model=List[QuoteOut])
def get_quotes(instrument: str) -> List[QuoteOut]:
    return [QuoteOut(**q) for q in storage.list_quotes(instrument)]


@app.get("/v1/fix/receipt/{fix_id}", response_model=FixOut)
def get_receipt(fix_id: str) -> FixOut:
    result = storage.get_fix(fix_id)
    if result is None:
        raise HTTPException(status_code=404, detail="fix not found")
    return FixOut(**result)
