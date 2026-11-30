from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import storage
    from app.main import app

    db = tmp_path / "fixing.db"
    monkeypatch.setenv("FIXING_DB_PATH", str(db))
    monkeypatch.setattr(storage, "_DB_PATH", str(db))
    with TestClient(app) as c:
        yield c


def q(source: str, price: int, start: int, end: int) -> dict:
    return {"source": source, "price": price, "start_block": start, "end_block": end}
