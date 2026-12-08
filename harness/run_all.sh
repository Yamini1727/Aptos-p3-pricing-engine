#!/usr/bin/env bash
# Full evidence run: fresh stack -> all tests -> steady load with a mid-load publish
# -> chaos load (api1 killed and restarted) -> invariant checker -> scorecard.
# Output: docs/results/*.json|txt and docs/results.md.   Usage: harness/run_all.sh [seconds]
set -uo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
DURATION=${1:-60}
OUT=docs/results
mkdir -p "$OUT"

echo "== fresh stack"
docker compose down -v >/dev/null 2>&1
docker compose up -d --build >/dev/null 2>&1
for _ in $(seq 1 60); do
  curl -sf localhost:8001/health >/dev/null && curl -sf localhost:8002/health >/dev/null && break
  sleep 1
done

echo "== tests"
for suite in unit golden property integration; do
  .venv/bin/pytest -q "tests/$suite" 2>&1 | tail -1 | tee "$OUT/pytest_$suite.txt"
done

echo "== engine benchmark (500 rules, 30-line carts)"
$PY -m harness.bench_engine | tee "$OUT/bench.txt"

echo "== greedy regret (2,000 carts)"
$PY -m harness.regret --out "$OUT/regret.json" >/dev/null

echo "== steady load: 200 req/s, publish a new version halfway"
$PY -m harness.load --rate 200 --duration "$DURATION" --publish-at "$(( DURATION / 2 ))" \
  --out "$OUT/steady.json" >/dev/null

echo "== chaos load: 200 req/s, kill api1 at 1/3, restart at 1/2"
$PY -m harness.load --rate 200 --duration "$DURATION" --seed 2 \
  --kill-at "$(( DURATION / 3 ))" --restart-at "$(( DURATION / 2 ))" --out "$OUT/chaos.json" >/dev/null

echo "== invariants"
$PY -m harness.invariants --out "$OUT/invariants.json"

echo "== scorecard"
$PY -m harness.scorecard
