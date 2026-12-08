"""Open-loop load test for POST /quotes (plus a small order flow).

Open loop: request i is sent at start + i/rate whatever the server does, and its
latency is measured from that SCHEDULED time. A slow server therefore cannot hide
its own delay by slowing the client down (no coordinated omission). The client's
own send lag is reported too, so an overloaded client is visible.

Optional events: --publish-at S publishes a second 500-rule version mid-load;
--kill-at S / --restart-at S kill and restart api1 (docker compose). On a connection
error a request is retried once on the other replica (like a load balancer would).
After the run, 200 random quotes are replayed through the API.

Usage: python -m harness.load --rate 200 --duration 60 --publish-at 20 --out results.json
"""

import argparse
import asyncio
import json
import random
import statistics
import time
from pathlib import Path

import httpx

from harness.catalog import random_cart, random_ruleset

URLS = ["http://localhost:8001", "http://localhost:8002"]
RETRYABLE = (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)


def pct(values: list[float], p: int) -> float | None:
    if len(values) < 2:
        return values[0] if values else None
    return round(statistics.quantiles(values, n=100, method="inclusive")[p - 1], 2)


async def setup(client: httpx.AsyncClient, seed: int) -> tuple[int, int]:
    """Store two 500-rule versions, publish the first, wait for both replicas."""
    versions = []
    for s in (seed, seed + 1000):
        doc = random_ruleset(random.Random(s), 500)
        r = await client.post(f"{URLS[0]}/rulesets", json={"rules": doc["rules"]})
        r.raise_for_status()
        versions.append(r.json()["version"])
    (await client.post(f"{URLS[0]}/rulesets/{versions[0]}/publish")).raise_for_status()
    for _ in range(50):
        live = [(await client.get(f"{u}/health")).json()["active_version"] for u in URLS]
        if live == [versions[0]] * 2:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(1.1)  # /health is one worker; let every worker's 1 s poll pick it up
    return versions[0], versions[1]


async def compose(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "compose",
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()


async def run(args) -> dict:
    rng = random.Random(args.seed)
    limits = httpx.Limits(max_connections=2000, max_keepalive_connections=400)
    async with httpx.AsyncClient(timeout=10, limits=limits) as client:
        v_old, v_new = await setup(client, args.seed)
        n = int(args.rate * args.duration)
        bodies = []
        for _ in range(n):
            customer = f"cust-{rng.randrange(2000)}" if rng.random() < 0.3 else None
            bodies.append(json.dumps({"cart": random_cart(rng, args.lines), "customer_id": customer}).encode())
        quotes, orders, events = [], [], []
        loop = asyncio.get_running_loop()
        start = loop.time() + 1.0

        async def post(i: int, path: str, content: bytes | None = None) -> tuple[httpx.Response, bool]:
            """Send to replica i % 2; on a connection error fail over to the other one, like a
            load balancer. Quotes are safe to repeat (pricing is read-only; at most an extra quote
            row), so they also fail over on a 2 s timeout. Orders are not retried here: a repeat
            would get 409 (one order per quote) rather than a double order."""
            is_quote = path == "/quotes"
            retry_on = RETRYABLE + ((httpx.TimeoutException,) if is_quote else ())
            target, failover = i % 2, False
            for attempt in range(2):
                try:
                    r = await client.post(
                        f"{URLS[target]}{path}",
                        content=content,
                        timeout=2.0 if is_quote else 10.0,
                        headers={"content-type": "application/json"},
                    )
                    return r, failover
                except retry_on:
                    if attempt:
                        raise
                    target, failover = 1 - target, True
            raise AssertionError

        async def order_flow(i: int, quote_id: str) -> None:
            t0 = loop.time()
            try:
                r, _ = await post(i, "/orders", json.dumps({"quote_id": quote_id}).encode())
                if r.status_code != 201:
                    orders.append({"ok": False, "status": r.status_code})
                    return
                order = r.json()
                r2, _ = await post(i, f"/orders/{order['order_id']}/confirm")
                if r2.status_code == 200 and i % 2 == 0:
                    ret = json.dumps({"sku": order["lines"][0]["sku"], "qty": 1}).encode()
                    await post(i, f"/orders/{order['order_id']}/returns", ret)
                orders.append(
                    {
                        "ok": r2.status_code == 200,
                        "status": r2.status_code,
                        "ms": (loop.time() - t0) * 1000,
                    }
                )
            except Exception as exc:  # counted, not raised: the load must keep going
                orders.append({"ok": False, "status": type(exc).__name__})

        async def one(i: int) -> None:
            scheduled = start + i / args.rate
            await asyncio.sleep(max(0.0, scheduled - loop.time()))
            sent = loop.time()
            rec = {"i": i, "at": scheduled - start, "lag_ms": (sent - scheduled) * 1000}
            try:
                r, rec["failover"] = await post(i, "/quotes", bodies[i])
                rec["status"] = r.status_code
                if r.status_code == 201:
                    body = r.json()
                    rec.update(quote_id=body["quote_id"], version=body["version"], replica=body["replica"])
                    timing = r.headers.get("server-timing", "")
                    if "dur=" in timing:
                        rec["engine_ms"] = float(timing.split("dur=")[1])
                    if i % 20 == 0:  # 5% of quotes become orders (confirm, some returns)
                        follow.append(asyncio.create_task(order_flow(i, body["quote_id"])))
            except Exception as exc:
                rec["status"] = type(exc).__name__
            rec["ms"] = (loop.time() - scheduled) * 1000  # from the SCHEDULED time
            quotes.append(rec)

        async def at(seconds: float, name: str, action) -> None:
            await asyncio.sleep(max(0.0, start + seconds - loop.time()))
            await action()
            events.append({"t": round(loop.time() - start, 2), "event": name})

        follow: list[asyncio.Task] = []
        jobs = [asyncio.create_task(one(i)) for i in range(n)]
        if args.publish_at is not None:
            jobs.append(
                asyncio.create_task(
                    at(
                        args.publish_at,
                        f"publish v{v_new}",
                        lambda: client.post(f"{URLS[0]}/rulesets/{v_new}/publish"),
                    )
                )
            )
        if args.kill_at is not None:
            jobs.append(asyncio.create_task(at(args.kill_at, "kill api1", lambda: compose("kill", "api1"))))
            jobs.append(asyncio.create_task(at(args.restart_at, "start api1", lambda: compose("start", "api1"))))
        await asyncio.gather(*jobs)
        await asyncio.gather(*follow)
        elapsed = loop.time() - start

        ok = [q for q in quotes if q["status"] == 201]
        replays = await replay_sample(client, ok, random.Random(args.seed + 1))

    lat = [q["ms"] for q in quotes if q["status"] == 201]
    engine = [q["engine_ms"] for q in ok if "engine_ms" in q]
    publish_t = next((e["t"] for e in events if e["event"].startswith("publish")), None)
    stale = [q["at"] - publish_t for q in ok if publish_t is not None and q["version"] == v_old and q["at"] > publish_t]
    return {
        "rate": args.rate,
        "duration_s": args.duration,
        "lines": args.lines,
        "sent": n,
        "achieved_rate": round(n / elapsed, 1),
        "ok": len(ok),
        "errors": {
            str(k): sum(1 for q in quotes if q["status"] == k) for k in {q["status"] for q in quotes} if k != 201
        },
        "failovers": sum(1 for q in quotes if q.get("failover")),
        "over_50ms": sum(1 for x in lat if x > 50),
        "over_1s": sum(1 for x in lat if x > 1000),
        "latency_ms": {
            "p50": pct(lat, 50),
            "p95": pct(lat, 95),
            "p99": pct(lat, 99),
            "max": round(max(lat), 2),
        },
        "engine_ms": {"p50": pct(engine, 50), "p95": pct(engine, 95), "max": round(max(engine), 2)},
        "client_send_lag_ms": {"p99": pct([q["lag_ms"] for q in quotes], 99)},
        "by_replica": {r: sum(1 for q in ok if q["replica"] == r) for r in ("api1", "api2")},
        "versions": {
            "old": v_old,
            "new": v_new,
            "old_served": sum(1 for q in ok if q["version"] == v_old),
            "new_served": sum(1 for q in ok if q["version"] == v_new),
            "old_served_after_publish_s": round(max(stale), 2) if stale else 0,
        },
        "orders": {"flows": len(orders), "ok": sum(1 for o in orders if o["ok"])},
        "replays": replays,
        "events": events,
    }


async def replay_sample(client: httpx.AsyncClient, ok: list[dict], rng: random.Random) -> dict:
    sample = rng.sample(ok, min(200, len(ok)))
    results = await asyncio.gather(
        *(client.get(f"{URLS[rng.randrange(2)]}/quotes/{q['quote_id']}/replay") for q in sample)
    )
    matched = [r.status_code == 200 and r.json()["matches"] for r in results]
    return {
        "checked": len(sample),
        "matched": sum(matched),
        "versions": sorted({q["version"] for q in sample}),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=float, default=200)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--lines", type=int, default=30)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--publish-at", type=float)
    parser.add_argument("--kill-at", type=float)
    parser.add_argument("--restart-at", type=float)
    parser.add_argument("--out")
    args = parser.parse_args()
    if (args.kill_at is None) != (args.restart_at is None):
        parser.error("--kill-at and --restart-at go together")
    started = time.time()
    summary = asyncio.run(run(args))
    summary["wall_s"] = round(time.time() - started, 1)
    text = json.dumps(summary, indent=2)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n")


if __name__ == "__main__":
    main()
