import time

from conftest import q


def test_two_routes_median_and_integer_mean(client):
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "I3",
            "start_block": 0,
            "end_block": 1_000_000_000,
            "quotes": [
                q("A", 10, 0, 1_000_000_000),
                q("B", 20, 0, 1_000_000_000),
                q("C", 100, 0, 1_000_000_000),
            ],
        },
    ).json()
    assert res["status"] == "fixed"
    assert res["block_count"] == 1_000_000_000
    assert res["arithmetic_mean"] == "20"
    assert res["total_numerator"] == str(20 * 1_000_000_000)
    assert res["total_denominator"] == "1"


def test_mixed_segments_exact_mean(client):
    # Two routes, per-block median averaged; result is an exact half.
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "I4",
            "start_block": 0,
            "end_block": 4,
            "quotes": [
                q("A", 1, 0, 4),
                q("B", 2, 0, 4),
            ],
        },
    ).json()
    # median = 1.5 each block -> total 6, mean 1.5
    assert res["arithmetic_mean"] == "1.5"
    assert res["mean_numerator"] == "3" and res["mean_denominator"] == "2"


def test_billion_block_fix_finishes_fast(client):
    start = 0
    end = 2**40  # ~1.1 trillion blocks, far beyond a billion
    t0 = time.perf_counter()
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IHUGE",
            "start_block": start,
            "end_block": end,
            "quotes": [q("A", 1, start, end), q("B", 3, start, end)],
        },
    ).json()
    elapsed = time.perf_counter() - t0
    assert res["status"] == "fixed"
    assert res["arithmetic_mean"] == "2"
    # Generous bound; the point is that it does not iterate over blocks.
    assert elapsed < 1.0


def test_first_gap_block_across_many_segments(client):
    client.post(
        "/v1/fix/IG/quotes",
        json={
            "instrument": "IG",
            "quotes": [
                q("A", 5, 0, 200),
                q("B", 6, 0, 31),
                q("B", 7, 50, 200),
                q("C", 8, 0, 200),
            ],
        },
    )
    res = client.post(
        "/v1/fix", json={"instrument": "IG", "start_block": 10, "end_block": 100}
    ).json()
    # Only A and C are effective for 31..50 -> only two? B has no quote there,
    # so two routes remain: no gap. Expire C early instead.
    assert res["status"] == "fixed"

    client.post(
        "/v1/fix/IG2/quotes",
        json={
            "instrument": "IG2",
            "quotes": [
                q("A", 5, 0, 200),
                q("B", 6, 0, 31),
                q("B", 7, 50, 200),
                q("C", 8, 0, 20),
            ],
        },
    )
    res = client.post(
        "/v1/fix", json={"instrument": "IG2", "start_block": 10, "end_block": 100}
    ).json()
    # 31..50: only A remains (B expired at 31, C at 20) -> gap at 31.
    assert res["first_gap_block"] == 31


def test_exclusive_end_means_quote_ending_at_end_is_not_needed_after(client):
    # Window [0, 5) with B ending exactly at 5: 0..5 fully covered.
    res = client.post(
        "/v1/fix",
        json={
            "instrument": "IE2",
            "start_block": 0,
            "end_block": 5,
            "quotes": [q("A", 1, 0, 5), q("B", 2, 0, 5)],
        },
    ).json()
    assert res["status"] == "fixed" and res["arithmetic_mean"] == "1.5"
