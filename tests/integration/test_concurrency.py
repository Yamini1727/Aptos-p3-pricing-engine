"""200 concurrent claims of one once-per-30-days offer, split across both replicas.
Exactly one order may get it, every run. Checked through the API and in Postgres."""

import os
import threading
from uuid import uuid4

import httpx
import psycopg
import pytest

from tests.integration.conftest import API1, API2
from tests.integration.test_api import LIMITED, SHIRT, applied

N, RUNS = 200, 5
DB = os.environ.get("DATABASE_URL", "postgresql://pricing:pricing@localhost:5432/pricing")


@pytest.mark.parametrize("run", range(RUNS))
def test_200_concurrent_claims_exactly_one_winner(api1, publish, run):
    if run == 0 or api1.get("/rulesets/active").json()["rules"] != LIMITED:
        publish(LIMITED)
    customer = f"race-{uuid4()}"
    limits = httpx.Limits(max_connections=N)
    clients = [httpx.Client(base_url=url, timeout=60, limits=limits) for url in (API1, API2)]
    try:
        quotes = []
        for i in range(N):
            q = clients[i % 2].post(
                "/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}
            )
            assert applied(q.json()) == ["L"]
            quotes.append(q.json()["quote_id"])

        barrier, responses = threading.Barrier(N), [None] * N

        def order(i: int) -> None:
            barrier.wait()
            responses[i] = clients[i % 2].post("/orders", json={"quote_id": quotes[i]})

        threads = [threading.Thread(target=order, args=(i,)) for i in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        for c in clients:
            c.close()

    assert all(r.status_code == 201 for r in responses), {r.status_code for r in responses}
    bodies = [r.json() for r in responses]
    winners = [b for b in bodies if applied(b) == ["L"]]
    losers = [
        b
        for b in bodies
        if b["trace"]["rejected"] == [{"rule": "L", "reason": "limit_already_used"}]
    ]
    assert len(winners) == 1, f"{len(winners)} winners"
    assert len(losers) == N - 1
    assert {b["replica"] for b in bodies} == {"api1", "api2"}

    with psycopg.connect(DB) as conn:
        rows = conn.execute(
            "SELECT order_id::text FROM offer_claims WHERE customer_id = %s AND rule_id = 'L'",
            (customer,),
        ).fetchall()
    assert rows == [(winners[0]["order_id"],)]
