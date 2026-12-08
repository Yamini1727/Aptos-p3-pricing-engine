"""HTTP API. Pricing endpoints are plain `def` so FastAPI runs them in its thread pool."""

import logging
import math
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field

from app.api import orders
from app.api.cache import RuleCache
from app.api.simulation import simulate
from app.db import store
from app.engine import compile_ruleset, price
from app.engine.pricing import MAX_UNITS, CartError, normalize_cart
from app.engine.rules import MAX_RULES, MAX_TEXT, RuleSetError

logging.basicConfig(level=logging.INFO)
REPLICA = os.environ.get("REPLICA_NAME", "local")
CUSTOMER_TIMEOUT_MS = int(os.environ.get("CUSTOMER_TIMEOUT_MS", "20"))
cache = RuleCache()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.pool.open(wait=True)
    cache.start()
    yield
    cache.stop()
    store.pool.close()


app = FastAPI(title="Aptos P3 pricing engine", lifespan=lifespan)

Text = Annotated[str, Field(min_length=1, max_length=MAX_TEXT, pattern=r"^[^\x00]+$")]
Version = Annotated[int, Path(ge=1, le=2**31 - 1)]


class RuleSetIn(BaseModel):
    rules: list[dict] = Field(max_length=MAX_RULES)


class SimulationIn(RuleSetIn):
    sample: int = Field(default=500, ge=1, le=5000)


class QuoteIn(BaseModel):
    cart: dict
    customer_id: Text | None = None


class OrderIn(BaseModel):
    quote_id: UUID


class ReturnIn(BaseModel):
    sku: Text
    qty: int = Field(ge=1, le=MAX_UNITS)


@app.exception_handler(RequestValidationError)
def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with where and what, but without echoing the input: it may hold NaN/Infinity,
    which JSON can't encode (the default handler would then fail with a 500)."""
    errors = [{"loc": [str(part) for part in e["loc"]], "msg": e["msg"]} for e in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
def database_unavailable(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": "database unavailable, try again"}, status_code=503)


def _storable(value, where: str = "body") -> None:
    """Postgres can't store NUL characters or NaN/Infinity: refuse them with a clear 422."""
    if isinstance(value, str) and "\x00" in value:
        raise HTTPException(422, f"{where}: text may not contain the NUL character")
    if isinstance(value, float) and not math.isfinite(value):
        raise HTTPException(422, f"{where}: numbers must be finite")
    if isinstance(value, dict):
        for key, item in value.items():
            _storable(key, where)
            _storable(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _storable(item, f"{where}[{i}]")


def _http(exc: Exception) -> HTTPException:
    status = 404 if isinstance(exc, orders.NotFound) else 409
    return HTTPException(status, str(exc))


@app.get("/health")
def health() -> dict:
    current = cache.current
    return {
        "status": "ok",
        "replica": REPLICA,
        "active_version": current.version if current else None,
    }


# --- rule sets ------------------------------------------------------------------


@app.post("/rulesets", status_code=201)
def create_ruleset(body: RuleSetIn) -> dict:
    _storable(body.rules, "rules")
    try:
        compile_ruleset({"version": 1, "rules": body.rules})  # validate before storing
    except RuleSetError as exc:
        raise HTTPException(422, str(exc)) from None
    return store.insert_ruleset({"rules": body.rules})


@app.post("/rulesets/{version}/publish")
def publish(version: Version) -> dict:
    if not store.publish(version):
        raise HTTPException(404, "no such rule-set version")
    cache.refresh()  # this replica switches now; the others within ~1 s (poll)
    return {"active_version": version}


@app.get("/rulesets/active")
def active_ruleset() -> dict:
    version = store.active_version()
    if version is None:
        raise HTTPException(404, "no rule set published yet")
    return {"version": version, **store.load_ruleset(version)}


@app.post("/simulations")
def run_simulation(body: SimulationIn) -> dict:
    """Reprice the most recent quotes under a draft rule set vs the live one (nothing is stored)."""
    _storable(body.rules, "rules")
    live = cache.current
    if live is None:
        raise HTTPException(503, "no rule set published yet")
    try:
        draft = compile_ruleset({"version": 1, "rules": body.rules})
    except RuleSetError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"replica": REPLICA, **simulate(store.recent_quotes(body.sample), live, draft)}


# --- quotes ---------------------------------------------------------------------


@app.post("/quotes", status_code=201)
def create_quote(body: QuoteIn, response: Response) -> dict:
    ruleset = cache.current  # read once: this quote uses exactly one version
    if ruleset is None:
        raise HTTPException(503, "no rule set published yet")
    customer = store.customer_context(body.customer_id, CUSTOMER_TIMEOUT_MS) if body.customer_id else {}
    now = datetime.now(UTC)
    start = time.perf_counter()
    try:
        cart = normalize_cart(body.cart)  # validated, one line per SKU: what is stored and replayed
        result = price(cart, ruleset, customer, now)
    except CartError as exc:
        raise HTTPException(422, str(exc)) from None
    engine_ms = (time.perf_counter() - start) * 1000
    quote_id = uuid4()
    store.insert_quote(quote_id, body.customer_id, cart, customer, now, result)
    response.headers["Server-Timing"] = f"engine;dur={engine_ms:.2f}"
    return {"quote_id": str(quote_id), "replica": REPLICA, **result}


@app.get("/quotes/{quote_id}")
def get_quote(quote_id: UUID) -> dict:
    quote = store.get_quote(quote_id)
    if quote is None:
        raise HTTPException(404, "no such quote")
    return {"quote_id": str(quote_id), "customer_id": quote["customer_id"], **quote["result"]}


@app.get("/quotes/{quote_id}/replay")
def replay(quote_id: UUID) -> dict:
    """Reprice with the quote's own version, cart, customer snapshot and time."""
    quote = store.get_quote(quote_id)
    if quote is None:
        raise HTTPException(404, "no such quote")
    ruleset = cache.get(quote["version"])
    again = price(quote["cart"], ruleset, quote["customer_ctx"], quote["priced_at"])
    original = quote["result"]
    return {
        "quote_id": str(quote_id),
        "version": quote["version"],
        "matches": again["total"] == original["total"] and again["trace_hash"] == original["trace_hash"],
        "original": {"total": original["total"], "trace_hash": original["trace_hash"]},
        "replayed": {
            "total": again["total"],
            "trace_hash": again["trace_hash"],
            "trace": again["trace"],
        },
        "replica": REPLICA,
    }


# --- orders ---------------------------------------------------------------------


@app.post("/orders", status_code=201)
def create_order(body: OrderIn) -> dict:
    quote = store.get_quote(body.quote_id)
    if quote is None:
        raise HTTPException(404, "no such quote")
    try:
        return {"replica": REPLICA, **orders.place_order(quote, cache.get(quote["version"]))}
    except orders.Conflict as exc:
        raise _http(exc) from None


@app.get("/orders/{order_id}")
def get_order(order_id: UUID) -> dict:
    order = store.get_order(order_id)
    if order is None:
        raise HTTPException(404, "no such order")
    return order


@app.post("/orders/{order_id}/confirm")
def confirm_order(order_id: UUID) -> dict:
    try:
        return orders.confirm(order_id)
    except (orders.Conflict, orders.NotFound) as exc:
        raise _http(exc) from None


@app.post("/orders/{order_id}/cancel")
def cancel_order(order_id: UUID) -> dict:
    try:
        return orders.cancel(order_id)
    except (orders.Conflict, orders.NotFound) as exc:
        raise _http(exc) from None


@app.post("/orders/{order_id}/returns", status_code=201)
def return_items(order_id: UUID, body: ReturnIn) -> dict:
    try:
        return orders.return_items(order_id, body.sku, body.qty)
    except (orders.Conflict, orders.NotFound) as exc:
        raise _http(exc) from None
