"""Orders: reserve once-per-30-days offers, confirm, cancel, return."""

from uuid import UUID, uuid4

import psycopg

from app.db import store
from app.engine import price
from app.engine.rules import CompiledRuleSet


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


def limited_rules(ruleset: CompiledRuleSet, result: dict) -> set[str]:
    """Applied rules that are once-per-30-days (they need a claim)."""
    limited = {r.id for r in ruleset.rules if r.once_per_30_days}
    return {a["rule"] for a in result["trace"]["applied"]} & limited


def place_order(quote: dict, ruleset: CompiledRuleSet) -> dict:
    """Reserve the quote's limited offers. If another order won one, reprice under the
    SAME version and time without it (trace: limit_already_used) and try again."""
    order_id = uuid4()
    result, customer = quote["result"], dict(quote["customer_ctx"])
    try:
        with store.pool.connection() as conn, conn.transaction():
            held: set[str] = set()
            while True:
                wanted = limited_rules(ruleset, result) - held
                lost = sorted(r for r in wanted if not store.claim_offer(conn, quote["customer_id"], r, order_id))
                held |= wanted - set(lost)
                if not lost:
                    break
                customer["used_offers"] = sorted(set(customer.get("used_offers", [])) | set(lost))
                result = price(quote["cart"], ruleset, customer, quote["priced_at"])
            keep = limited_rules(ruleset, result)
            store.release_claims(conn, order_id, sorted(held - keep))
            store.insert_order(conn, order_id, quote, result, sorted(keep))
    except psycopg.errors.UniqueViolation:
        raise Conflict("an order already exists for this quote") from None
    return {
        "order_id": str(order_id),
        "status": "RESERVED",
        "repriced": result is not quote["result"],
        "claimed": sorted(keep),
        **{k: result[k] for k in ("version", "subtotal", "total", "lines", "trace", "trace_hash")},
    }


def _must_exist(order_id: UUID) -> None:
    if store.get_order(order_id) is None:
        raise NotFound("no such order")


def confirm(order_id: UUID) -> dict:
    _must_exist(order_id)
    with store.pool.connection() as conn:
        with conn.transaction():
            order = store.confirm_order(conn, order_id)
            if order is None:
                raise Conflict("order is not RESERVED (already confirmed or cancelled)")
            redeemed = store.redeem_claims(conn, order_id)
            if sorted(redeemed) == sorted(order["claimed"]):
                return {
                    "order_id": str(order_id),
                    "status": "CONFIRMED",
                    "redeemed": sorted(redeemed),
                }
            raise psycopg.Rollback()  # a hold expired: don't give the discount without the claim
        with conn.transaction():
            store.cancel_order(conn, order_id)
            store.release_claims(conn, order_id)
    raise Conflict("offer hold expired; order cancelled, please re-quote")


def cancel(order_id: UUID) -> dict:
    _must_exist(order_id)
    with store.pool.connection() as conn, conn.transaction():
        if not store.cancel_order(conn, order_id):
            raise Conflict("only a RESERVED order can be cancelled")
        store.release_claims(conn, order_id)
    return {"order_id": str(order_id), "status": "CANCELLED"}


def return_items(order_id: UUID, sku: str, qty: int) -> dict:
    """Refund what the customer actually paid for the units. Cumulative rounding, so
    returning a whole line in any number of steps refunds exactly its `paid`."""
    with store.pool.connection() as conn, conn.transaction():
        line = store.lock_line(conn, order_id, sku)
        if line is None:
            raise NotFound("no such order line")
        if line["status"] != "CONFIRMED":
            raise Conflict("only a CONFIRMED order can be returned")
        returned = line["returned_qty"] + qty
        if returned > line["qty"]:
            raise Conflict(f"only {line['qty'] - line['returned_qty']} left to return")
        refund = line["paid"] * returned // line["qty"] - line["refunded"]
        store.record_return(conn, uuid4(), order_id, line, qty, refund)
    return {"order_id": str(order_id), "sku": sku, "qty": qty, "refund": refund}
