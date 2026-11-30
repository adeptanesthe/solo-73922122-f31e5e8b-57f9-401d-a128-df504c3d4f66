import threading

from conftest import q


def test_fix_two_routes_and_replay(client):
    payload = {
        "instrument": "IX",
        "start_block": 0,
        "end_block": 10,
        "quotes": [q("A", 100, 0, 10), q("B", 200, 0, 10)],
    }
    first = client.post("/v1/fix", json=payload).json()
    assert first["status"] == "fixed"
    assert first["arithmetic_mean"] == "150"
    assert first["block_count"] == 10
    assert first["idempotent_replay"] is False

    second = client.post("/v1/fix", json=payload).json()
    assert second["fix_id"] == first["fix_id"]
    assert second["receipt_id"] == first["receipt_id"]
    assert second["idempotent_replay"] is True

    receipt = client.get(f"/v1/fix/receipt/{first['fix_id']}").json()
    assert receipt["arithmetic_mean"] == "150"
    assert receipt["receipt_id"] == first["receipt_id"]


def test_fix_from_stored_quotes_only(client):
    client.post(
        "/v1/fix/IX/quotes",
        json={"instrument": "IX", "quotes": [q("A", 10, 0, 10), q("B", 20, 0, 10)]},
    )
    res = client.post(
        "/v1/fix", json={"instrument": "IX", "start_block": 0, "end_block": 10}
    ).json()
    assert res["status"] == "fixed" and res["arithmetic_mean"] == "15"


def test_gap_is_reported_and_quotes_not_stored(client):
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IY",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 1, 0, 10), q("B", 2, 0, 4)],
        },
    ).json()
    assert res["status"] == "rejected"
    assert res["first_gap_block"] == 4
    assert res["reason"].startswith("fewer than two")
    assert client.get("/v1/fix/IY/quotes").json() == []


def test_window_semantics_exclusive_end(client):
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IZ",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 5, 0, 10), q("B", 7, 0, 10), q("C", 100, 10, 20)],
        },
    )
    assert res.status_code == 422  # C does not overlap the window


def test_quote_backfill_after_fixing_is_rejected(client):
    fix = client.post(
        "/v1/fix",
        json={
            "instrument": "IB",
            "start_block": 0,
            "end_block": 100,
            "quotes": [q("A", 100, 0, 100), q("B", 200, 0, 100)],
        },
    ).json()
    assert fix["status"] == "fixed"

    # Adding a third route to part of the fixed window changes the median there.
    res = client.post(
        "/v1/fix/IB/quotes",
        json={"instrument": "IB", "quotes": [q("C", 1000, 50, 100)]},
    ).json()
    assert res["status"] == "rejected"
    assert res["first_rejected_block"] == 50
    assert client.get("/v1/fix/IB/quotes").json() == [
        {"source": "A", "price": 100, "start_block": 0, "end_block": 100},
        {"source": "B", "price": 200, "start_block": 0, "end_block": 100},
    ]

    # Outside the fixed window it is fine.
    ok = client.post(
        "/v1/fix/IB/quotes",
        json={"instrument": "IB", "quotes": [q("C", 1000, 100, 200)]},
    ).json()
    assert ok["status"] == "accepted"


def test_correction_that_keeps_median_is_allowed(client):
    client.post(
        "/v1/fix",
        json={
            "instrument": "IC",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 100, 0, 10), q("B", 200, 0, 10)],
        },
    )
    # Extending B's expiry is harmless.
    res = client.post(
        "/v1/fix/IC/quotes",
        json={"instrument": "IC", "quotes": [q("B", 200, 0, 50)]},
    ).json()
    assert res["status"] == "accepted"


def test_overlapping_correction_that_changes_median_is_rejected(client):
    client.post(
        "/v1/fix",
        json={
            "instrument": "ID",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 100, 0, 10), q("B", 200, 0, 10)],
        },
    )
    # B's quote starts at 0 (the correction route must be that same start to
    # correct it); changing its price alters the fixed median.
    res = client.post(
        "/v1/fix/ID/quotes",
        json={"instrument": "ID", "quotes": [q("B", 300, 0, 10)]},
    ).json()
    assert res["status"] == "rejected"
    assert res["first_rejected_block"] == 0
    assert [x["price"] for x in client.get("/v1/fix/ID/quotes").json()] == [100, 200]


def test_backfill_creating_gap_inside_fixed_window_is_rejected(client):
    init = client.post(
        "/v1/fix",
        json={
            "instrument": "ID2",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 100, 0, 10), q("B", 200, 0, 10)],
        },
    ).json()
    assert init["status"] == "fixed"
    # Correct B's expiry to 6 (same source/start route). The median for 0..6
    # is unchanged, but blocks 6..10 lose B: a gap inside the fixed window.
    res = client.post(
        "/v1/fix/ID2/quotes",
        json={"instrument": "ID2", "quotes": [q("B", 200, 0, 6)]},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "rejected"
    assert body["first_rejected_block"] == 6
    # Original quote retained.
    stored = client.get("/v1/fix/ID2/quotes").json()
    assert {x["source"]: x["end_block"] for x in stored} == {"A": 10, "B": 10}


def test_same_window_resubmitted_with_changed_quotes_is_rejected(client):
    first = client.post(
        "/v1/fix",
        json={
            "instrument": "IE",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 100, 0, 10), q("B", 200, 0, 10)],
        },
    ).json()
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IE",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 100, 0, 10), q("B", 500, 0, 10)],
        },
    ).json()
    assert res["status"] == "rejected"
    assert res["first_rejected_block"] == 0
    # Original quotes are kept.
    stored = client.get("/v1/fix/IE/quotes").json()
    assert {x["source"]: x["price"] for x in stored} == {"A": 100, "B": 200}
    assert client.get(f"/v1/fix/receipt/{first['fix_id']}").json()["arithmetic_mean"] == "150"


def test_billion_block_window(client):
    start = 1_000_000_000
    end = start + 1_234_567_890
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IBIG",
            "start_block": start,
            "end_block": end,
            "quotes": [
                q("A", 10, start, end),
                q("B", 20, start, end),
                q("C", 100, start, end),
            ],
        },
    ).json()
    assert res["status"] == "fixed"
    assert res["block_count"] == 1_234_567_890
    assert res["arithmetic_mean"] == "20"


def test_validation_errors(client):
    bad = client.post(
        "/v1/fix",
        json={"instrument": "X", "start_block": 5, "end_block": 5, "quotes": []},
    )
    assert bad.status_code == 422
    negative = client.post(
        "/v1/fix",
        json={"instrument": "X", "start_block": 0, "end_block": 5, "quotes": [q("A", -1, 0, 5)]},
    )
    assert negative.status_code == 422
    duplicate = client.post(
        "/v1/fix",
        json={
            "instrument": "X",
            "start_block": 0,
            "end_block": 5,
            "quotes": [q("A", 1, 0, 5), q("A", 2, 0, 5)],
        },
    )
    assert duplicate.status_code == 422


def test_backfill_before_fixing_changes_result(client):
    # Quote backfill before fixing is allowed even with >1 quote per source.
    r = client.post(
        "/v1/fix/IS/quotes",
        json={"instrument": "IS", "quotes": [q("A", 10, 0, 5), q("A", 30, 5, 10)]},
    )
    assert r.json()["status"] == "accepted"
    r = client.post(
        "/v1/fix/IS/quotes",
        json={"instrument": "IS", "quotes": [q("B", 20, 0, 10)]},
    )
    assert r.json()["status"] == "accepted"
    res = client.post(
        "/v1/fix", json={"instrument": "IS", "start_block": 0, "end_block": 10}
    ).json()
    # medians: (10+20)/2=15 for 0..5, (30+20)/2=25 for 5..10 -> 20
    assert res["status"] == "fixed" and res["arithmetic_mean"] == "20"


def test_fix_request_rejects_duplicate_route_in_payload(client):
    # Same (source, start_block) twice -> ambiguous overwrite, rejected.
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "X",
            "start_block": 0,
            "end_block": 10,
            "quotes": [q("A", 1, 0, 10), q("A", 2, 0, 10)],
        },
    )
    assert res.status_code == 422


def test_fix_payload_allows_successive_quotes_per_source(client):
    # One source may carry several successive quotes in a single payload.
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "X2",
            "start_block": 0,
            "end_block": 10,
            "quotes": [
                q("A", 1, 0, 5),
                q("A", 3, 5, 10),
                q("B", 2, 0, 10),
            ],
        },
    ).json()
    # medians: (1+2)/2=1.5 for 0..5, (3+2)/2=2.5 for 5..10 -> mean 2
    assert res["status"] == "fixed" and res["arithmetic_mean"] == "2"


def test_concurrent_fix_and_quote_update_serialize(client):
    """Two fixings of adjacent windows and a quote update race; every fix
    must see a consistent snapshot and the update must not corrupt receipts."""
    barrier = threading.Barrier(3)
    results = {}

    def do_fix(name, start, end):
        barrier.wait()
        results[name] = client.post(
            "/v1/fix",
            json={
                "instrument": "IRACE",
                "start_block": start,
                "end_block": end,
                "quotes": [q("A", 10, start, end), q("B", 20, start, end)],
            },
        ).json()

    def do_update():
        barrier.wait()
        results["update"] = client.post(
            "/v1/fix/IRACE/quotes",
            json={"instrument": "IRACE", "quotes": [q("C", 99, 0, 200)]},
        ).json()

    threads = [
        threading.Thread(target=do_fix, args=("f1", 0, 100)),
        threading.Thread(target=do_fix, args=("f2", 100, 200)),
        threading.Thread(target=do_update),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results["f1"]["status"] == "fixed"
    assert results["f2"]["status"] == "fixed"
    # The update was either accepted before both fixes (changing medians, so
    # it must be rejected once any fixed window exists) or rejected.
    if results["update"]["status"] == "rejected":
        assert results["update"]["first_rejected_block"] in (0, 100)
    else:
        assert results["update"]["status"] == "accepted"
    # Receipts are immutable and retrievable.
    for key in ("f1", "f2"):
        got = client.get(f"/v1/fix/receipt/{results[key]['fix_id']}").json()
        assert got["mean_numerator"] == results[key]["mean_numerator"]
