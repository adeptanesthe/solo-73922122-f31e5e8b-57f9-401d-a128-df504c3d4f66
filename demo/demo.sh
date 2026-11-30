#!/usr/bin/env bash
# End-to-end demonstration against a running instance (default http://localhost:8000).
# Every request is directly sendable: copy the curl lines, or run this script.
set -euo pipefail

BASE="${BASE:-http://localhost:8000}"

say() { printf '\n=== %s ===\n' "$1"; }
post() { curl -sS -X POST "$BASE$1" -H 'Content-Type: application/json' -d "$2"; echo; }

say "1. Health"
curl -sS "$BASE/healthz"; echo

say "2. Backfill three quote routes for DEMO-MED (B changes price mid-window)"
# A: 100 over [1000,2000)
# B: 200 over [1000,1500) then 400 over [1500,2000)
# C: 300 over [1000,2000)
# Per-block median: 200 for blocks 1000-1499, 300 for 1500-1999 -> mean 250.
post /v1/fix/DEMO-MED/quotes '{
  "instrument": "DEMO-MED",
  "quotes": [
    {"source": "A", "price": 100, "start_block": 1000, "end_block": 2000},
    {"source": "B", "price": 200, "start_block": 1000, "end_block": 1500},
    {"source": "B", "price": 400, "start_block": 1500, "end_block": 2000},
    {"source": "C", "price": 300, "start_block": 1000, "end_block": 2000}
  ]
}'

say "3. Fix [1000, 2000) using the stored quotes"
post /v1/fix '{"instrument": "DEMO-MED", "start_block": 1000, "end_block": 2000, "quotes": []}'

say "4. Resend the same fixing window (same receipt, idempotent_replay=true)"
post /v1/fix '{"instrument": "DEMO-MED", "start_block": 1000, "end_block": 2000, "quotes": []}'

say "5. Reject: a correction that would change the fixed median at block 1000"
post /v1/fix/DEMO-MED/quotes '{
  "instrument": "DEMO-MED",
  "quotes": [{"source": "B", "price": 999, "start_block": 1000, "end_block": 1500}]
}'

say "6. Gap demo: only one route is effective from block 40 onward"
post /v1/fix '{
  "instrument": "DEMO-GAP",
  "start_block": 0,
  "end_block": 100,
  "quotes": [
    {"source": "A", "price": 10, "start_block": 0, "end_block": 100},
    {"source": "B", "price": 20, "start_block": 0, "end_block": 40}
  ]
}'
say "   The rejected request's quotes are rolled back (should be empty):"
curl -sS "$BASE/v1/fix/DEMO-GAP/quotes"; echo

say "7. Fix a 1.2-billion-block window in constant time"
post /v1/fix '{
  "instrument": "DEMO-BIG",
  "start_block": 0,
  "end_block": 1234567890,
  "quotes": [
    {"source": "A", "price": 10, "start_block": 0, "end_block": 1234567890},
    {"source": "B", "price": 20, "start_block": 0, "end_block": 1234567890}
  ]
}'

say "8. Stored quotes"
curl -sS "$BASE/v1/fix/DEMO-MED/quotes"; echo
