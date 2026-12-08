# Aptos P3 – pricing engine

Work in progress. Sections to come: quick start, tests, harness, API, design summary, DoD evidence, assumptions, known limits, next week.

## Quick start
```bash
docker compose up --build
curl localhost:8001/health
curl localhost:8002/health
```

## Local dev
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

## Engine benchmark (no HTTP, no DB)
```bash
.venv/bin/python -m harness.bench_engine --rules 200 --carts 2000
```
