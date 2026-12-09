# Component diagram

Matches `docker-compose.yml` (postgres:16 + two identical API replicas built from one `Dockerfile`) and what
`harness/` drives.

```mermaid
flowchart LR
    subgraph harness["harness/ (separate from app code)"]
        load["load.py<br/>open-loop 200 req/s<br/>publish + kill events"]
        demo["demo.sh (curl)"]
        inv["invariants.py"]
        offline["regret.py · bench_engine.py<br/>(call the engine directly)"]
    end

    subgraph api1["api1 :8001 → container :8000"]
        w1["uvicorn worker ×2, each with:<br/>FastAPI routes · RuleCache (poll 1 s)<br/>engine (pure: compile · search · trace · spread)"]
    end

    subgraph api2["api2 :8002 → container :8000"]
        w2["uvicorn worker ×2, each with:<br/>FastAPI routes · RuleCache (poll 1 s)<br/>engine (pure)"]
    end

    subgraph pg["postgres:16 :5432 (healthcheck; APIs start after it is healthy)"]
        rs[("rule_sets<br/>active_version")]
        q[("quotes")]
        o[("orders · order_lines<br/>returns")]
        oc[("offer_claims<br/>PK customer + rule")]
    end

    load -- "HTTP: quotes, orders, replays<br/>(fails over to the other replica)" --> w1 & w2
    load -. "docker compose kill / start api1" .-> api1
    demo --> w1 & w2
    inv -- "read-only SQL" --> pg
    offline -. "imports app/engine" .-> w1

    w1 & w2 -- "poll active_version · publish = 1 UPDATE" --> rs
    w1 & w2 -- "write quote (for replay) · read recent quotes (simulation)" --> q
    w1 & w2 -- "customer context: visits this month (20 ms timeout)" --> o
    w1 & w2 -- "customer context: offers held/used<br/>claim = INSERT … ON CONFLICT … WHERE expired RETURNING" --> oc
    w1 & w2 -- "orders, confirm, cancel, returns" --> o
```

`POST /quotes`: read the worker's `RuleCache.current` once → customer context (one query over `orders` and
`offer_claims`, 20 ms timeout; on timeout customer-gated rules are skipped) → engine → insert the quote row →
response with `Server-Timing: engine;dur=…`.
