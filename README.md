# Aptos P3 – pricing engine

Work in progress. Sections to come: quick start, tests, harness, API, design summary, DoD evidence, assumptions, known limits, next week.

## Quick start
```bash
docker compose up --build
curl localhost:8001/health
curl localhost:8002/health
```

## Local dev and tests
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                                   # all tests (~6 s)
HYPOTHESIS_PROFILE=thorough .venv/bin/pytest tests/property   # 20,000 random carts vs the oracle
```
- `tests/golden/`: 40 hand-computed carts (8 where a greedy pricer is wrong), each with a one-line "why".
- `tests/oracle.py`: brute-force pricer written independently of the engine; Hypothesis checks engine == oracle.
- `tests/property/`: spread properties (exact sum, within 1 unit, ties to the last line) and money invariants.

## Engine benchmark (no HTTP, no DB)
```bash
.venv/bin/python -m harness.bench_engine          # spec target: 500 rules, 30-line carts
```
Generator assumptions (`harness/catalog.py`): 5,000 SKUs in 50 categories, 20% popular SKUs get 80% of
rule targets and cart picks, 1 in 10 item rules targets a whole category, 15% of rules in 25 exclusivity groups.
```bash
```
