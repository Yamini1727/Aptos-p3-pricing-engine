# Component diagram

Matches what `docker compose up` starts and what `harness/` drives.

```mermaid
flowchart LR
    subgraph harness["harness/ (separate from app code)"]
        load["load.py<br/>open-loop 200 req/s<br/>publish + kill events"]
        inv["invariants.py"]
        demo["demo.sh / curl"]
    end

    subgraph api1["api1 :8001 (2 uvicorn workers)"]
        r1["FastAPI routes"] --> e1["engine (pure)<br/>compile · B&B search · trace · spread"]
        c1["RuleCache<br/>poll 1 s, compile, swap"] --> r1
    end

    subgraph api2["api2 :8002 (2 uvicorn workers)"]
        r2["FastAPI routes"] --> e2["engine (pure)"]
        c2["RuleCache<br/>poll 1 s, compile, swap"] --> r2
    end

    subgraph pg["postgres:16"]
        rs[("rule_sets<br/>active_version")]
        q[("quotes")]
        o[("orders · order_lines<br/>returns")]
        oc[("offer_claims<br/>PK customer+rule")]
    end

    load -- "quotes / orders<br/>(fails over to other replica)" --> r1 & r2
    demo --> r1 & r2
    inv -- "read-only SQL" --> pg
    c1 & c2 -- "SELECT active_version" --> rs
    r1 & r2 -- "publish = 1 UPDATE" --> rs
    r1 & r2 -- "store quote (replay)<br/>customer ctx, 20 ms timeout" --> q
    r1 & r2 -- "claim = INSERT ... ON CONFLICT<br/>... WHERE expired RETURNING" --> oc
    r1 & r2 --> o
```

Request path for `POST /quotes`: read `RuleCache.current` once → customer context (one indexed query,
20 ms timeout) → engine → insert quote row → response with `Server-Timing: engine;dur=…`.
