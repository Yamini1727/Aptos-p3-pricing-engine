# Aptos P3 – pricing engine

Work in progress. Sections to come: quick start, tests, harness, API, design summary, DoD evidence, assumptions, known limits, next week.

## Quick start
```bash
docker compose up --build
curl localhost:8001/health
curl localhost:8002/health
```

## API (curl)
```bash
# store a rule set (validated), then publish it (atomic; other replica follows within ~1 s)
curl -s -XPOST localhost:8001/rulesets -H 'content-type: application/json' -d '{"rules":[
  {"id":"Y","benefit":{"type":"percent_off","bp":4000,"match":{"skus":["shirt"]}}}]}'
curl -s -XPOST localhost:8001/rulesets/1/publish
# quote (any replica), replay it, order it, confirm, return a line
curl -s -XPOST localhost:8002/quotes -H 'content-type: application/json' -d '{"customer_id":"c1",
  "cart":{"lines":[{"sku":"shirt","category":"apparel","unit_price":2000,"qty":2}]}}'
curl -s localhost:8001/quotes/<quote_id>/replay
curl -s -XPOST localhost:8001/orders -H 'content-type: application/json' -d '{"quote_id":"<quote_id>"}'
curl -s -XPOST localhost:8001/orders/<order_id>/confirm      # or /cancel
curl -s -XPOST localhost:8001/orders/<order_id>/returns -H 'content-type: application/json' -d '{"sku":"shirt","qty":1}'
```
Other endpoints: `GET /health`, `GET /rulesets/active`, `GET /quotes/{id}`, `GET /orders/{id}`.

## Local dev and tests
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                                   # all tests (~13 s; integration tests need the stack up)
HYPOTHESIS_PROFILE=thorough .venv/bin/pytest tests/property   # 20,000 random carts vs the oracle
```
- `tests/golden/`: 40 hand-computed carts (8 where a greedy pricer is wrong), each with a one-line "why".
- `tests/oracle.py`: brute-force pricer written independently of the engine; Hypothesis checks engine == oracle.
- `tests/property/`: spread properties (exact sum, within 1 unit, ties to the last line) and money invariants.

## Harness: load, chaos, invariants, scorecard
```bash
harness/run_all.sh          # ~3 min: fresh stack, all tests, steady + chaos load, invariants -> docs/results.md
```
- `harness/load.py`: **open-loop** load (request *i* is sent at `start + i/rate` whatever the server does; latency
  is measured from that scheduled time, so a slow server can't hide its delay). Reports p50/p95/p99, engine time
  (`Server-Timing`), the client's own send lag, errors and failovers; `--publish-at` publishes a new version
  mid-load; `--kill-at/--restart-at` kill and restart api1; afterwards 200 random quotes are replayed.
- `harness/invariants.py`: reads Postgres and checks every quote (money, units used once, exclusivity, trace hash,
  offline replay, no truncated search), every order and return, and the once-per-30-days limit.
- Latest numbers: [docs/results.md](docs/results.md).

## Known limits (so far)
- No load balancer: the load client plays one. It fails over to the other replica on a connection error, and for
  quotes (safe to repeat) also on a 2 s timeout. While api1 restarts, a handful of quotes take ~2 s (see results).
- Every quote writes a row (that is what makes replay possible), so with Postgres down quotes fail. A slow
  customer lookup (> 20 ms) only skips customer-gated rules (`customer_state_unavailable`).
- "Nth visit in month" is checked at quote time; it is not re-checked when the order is placed.
- Once-per-30-days is keyed by rule id, so a rule must keep its id across rule-set versions.
- A replica may serve the previous rule-set version for up to ~1 s after a publish (poll interval).
- Stackable rules (a second discount on an already-discounted unit) are not supported.

## Engine benchmark (no HTTP, no DB)
```bash
.venv/bin/python -m harness.bench_engine          # spec target: 500 rules, 30-line carts
```
Generator assumptions (`harness/catalog.py`): 5,000 SKUs in 50 categories, 20% popular SKUs get 80% of
rule targets and cart picks, 1 in 10 item rules targets a whole category, 15% of rules in 25 exclusivity groups.
```bash
```
