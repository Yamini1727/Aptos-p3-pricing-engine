"""All SQL lives here: one small function per statement. Time comes from the DB clock."""

import hashlib
import json
import os
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://pricing:pricing@localhost:5432/pricing")
pool = ConnectionPool(DATABASE_URL, min_size=2, max_size=10, open=False, kwargs={"row_factory": dict_row})

MONTH_START_IST = "date_trunc('month', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'"


# --- rule sets ----------------------------------------------------------------


def insert_ruleset(doc: dict) -> dict:
    checksum = hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with pool.connection() as conn:
        return conn.execute(
            "INSERT INTO rule_sets (doc, checksum) VALUES (%s, %s) RETURNING version, checksum",
            (Jsonb(doc), checksum),
        ).fetchone()


def publish(version: int) -> bool:
    """Flip the live version in one statement; False if the version doesn't exist."""
    with pool.connection() as conn:
        exists = conn.execute("SELECT 1 FROM rule_sets WHERE version = %s", (version,)).fetchone()
        if exists:
            conn.execute("UPDATE active_version SET version = %s, published_at = now()", (version,))
        return bool(exists)


def active_version() -> int | None:
    with pool.connection() as conn:
        return conn.execute("SELECT version FROM active_version").fetchone()["version"]


def load_ruleset(version: int) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT doc FROM rule_sets WHERE version = %s", (version,)).fetchone()
        return row["doc"] if row else None


# --- customer state -------------------------------------------------------------


def customer_context(customer_id: str, timeout_ms: int) -> dict:
    """Visits this month + offers still held/used. {} if the DB is too slow or down,
    so customer-gated rules are skipped (customer_state_unavailable) but the quote works."""
    try:
        with pool.connection(timeout=timeout_ms / 1000) as conn, conn.transaction():
            conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
            row = conn.execute(
                f"""
                SELECT
                  (SELECT count(*) FROM orders
                    WHERE customer_id = %(c)s AND status = 'CONFIRMED'
                      AND confirmed_at >= {MONTH_START_IST}) AS visits,
                  (SELECT coalesce(array_agg(rule_id ORDER BY rule_id), '{{}}') FROM offer_claims
                    WHERE customer_id = %(c)s
                      AND ((status = 'REDEEMED' AND window_until > now())
                        OR (status = 'RESERVED' AND hold_until > now()))) AS used
                """,
                {"c": customer_id},
            ).fetchone()
        return {"visits_this_month": row["visits"], "used_offers": list(row["used"])}
    except (psycopg.OperationalError, PoolTimeout):  # includes statement timeout
        return {}


# --- quotes ---------------------------------------------------------------------


def insert_quote(quote_id: UUID, customer_id, cart, customer_ctx, priced_at, result) -> None:
    with pool.connection() as conn:
        conn.execute(
            """INSERT INTO quotes (id, customer_id, cart, customer_ctx, priced_at,
                                   version, result, total, trace_hash)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                quote_id,
                customer_id,
                Jsonb(cart),
                Jsonb(customer_ctx),
                priced_at,
                result["version"],
                Jsonb(result),
                result["total"],
                result["trace_hash"],
            ),
        )


def get_quote(quote_id: UUID) -> dict | None:
    with pool.connection() as conn:
        return conn.execute("SELECT * FROM quotes WHERE id = %s", (quote_id,)).fetchone()


# --- orders (these take a connection: the caller owns the transaction) ------------


def claim_offer(conn, customer_id: str, rule_id: str, order_id: UUID) -> bool:
    """Reserve a once-per-30-days offer. True = won. Concurrent claims of the same
    (customer, rule) wait on the row lock, then see the winner's row and lose."""
    row = conn.execute(
        """
        INSERT INTO offer_claims (customer_id, rule_id, status, hold_until, order_id)
        VALUES (%s, %s, 'RESERVED', now() + interval '15 minutes', %s)
        ON CONFLICT (customer_id, rule_id) DO UPDATE
          SET status = 'RESERVED', hold_until = EXCLUDED.hold_until,
              window_until = NULL, order_id = EXCLUDED.order_id
          WHERE (offer_claims.status = 'REDEEMED' AND offer_claims.window_until <= now())
             OR (offer_claims.status = 'RESERVED' AND offer_claims.hold_until <= now())
        RETURNING order_id
        """,
        (customer_id, rule_id, order_id),
    ).fetchone()
    return row is not None


def release_claims(conn, order_id: UUID, rule_ids: list[str] | None = None) -> None:
    if rule_ids is None:
        conn.execute("DELETE FROM offer_claims WHERE order_id = %s AND status = 'RESERVED'", (order_id,))
    else:
        conn.execute(
            "DELETE FROM offer_claims WHERE order_id = %s AND rule_id = ANY(%s) AND status = 'RESERVED'",
            (order_id, rule_ids),
        )


def insert_order(conn, order_id: UUID, quote: dict, result: dict, claimed: list[str]) -> None:
    conn.execute(
        """INSERT INTO orders (id, quote_id, customer_id, status, version, total, result, claimed)
           VALUES (%s, %s, %s, 'RESERVED', %s, %s, %s, %s)""",
        (
            order_id,
            quote["id"],
            quote["customer_id"],
            result["version"],
            result["total"],
            Jsonb(result),
            claimed,
        ),
    )
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO order_lines
                 (order_id, line_no, sku, qty, unit_price, amount, discount, paid)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            [
                (
                    order_id,
                    n,
                    ln["sku"],
                    ln["qty"],
                    ln["unit_price"],
                    ln["amount"],
                    ln["discount"],
                    ln["paid"],
                )
                for n, ln in enumerate(result["lines"], start=1)
            ],
        )


def get_order(order_id: UUID) -> dict | None:
    with pool.connection() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
        if order:
            order["lines"] = conn.execute(
                "SELECT * FROM order_lines WHERE order_id = %s ORDER BY line_no", (order_id,)
            ).fetchall()
        return order


def confirm_order(conn, order_id: UUID) -> dict | None:
    return conn.execute(
        """UPDATE orders SET status = 'CONFIRMED', confirmed_at = now()
           WHERE id = %s AND status = 'RESERVED' RETURNING claimed""",
        (order_id,),
    ).fetchone()


def redeem_claims(conn, order_id: UUID) -> list[str]:
    """RESERVED -> REDEEMED for 30 days, only if the hold hasn't expired."""
    rows = conn.execute(
        """UPDATE offer_claims
           SET status = 'REDEEMED', window_until = now() + interval '30 days', hold_until = NULL
           WHERE order_id = %s AND status = 'RESERVED' AND hold_until > now()
           RETURNING rule_id""",
        (order_id,),
    ).fetchall()
    return [r["rule_id"] for r in rows]


def cancel_order(conn, order_id: UUID) -> bool:
    row = conn.execute(
        "UPDATE orders SET status = 'CANCELLED' WHERE id = %s AND status = 'RESERVED' RETURNING id",
        (order_id,),
    ).fetchone()
    return row is not None


def lock_line(conn, order_id: UUID, sku: str) -> dict | None:
    return conn.execute(
        """SELECT o.status, l.line_no, l.qty, l.paid, l.returned_qty, l.refunded
           FROM order_lines l JOIN orders o ON o.id = l.order_id
           WHERE l.order_id = %s AND l.sku = %s FOR UPDATE OF l""",
        (order_id, sku),
    ).fetchone()


def record_return(conn, return_id: UUID, order_id: UUID, line: dict, qty: int, refund: int) -> None:
    conn.execute(
        "UPDATE order_lines SET returned_qty = returned_qty + %s, refunded = refunded + %s "
        "WHERE order_id = %s AND line_no = %s",
        (qty, refund, order_id, line["line_no"]),
    )
    conn.execute(
        "INSERT INTO returns (id, order_id, line_no, qty, refund) VALUES (%s, %s, %s, %s, %s)",
        (return_id, order_id, line["line_no"], qty, refund),
    )


def recent_quotes(limit: int) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            "SELECT id, cart, customer_ctx, priced_at FROM quotes ORDER BY created_at DESC LIMIT %s", (limit,)
        ).fetchall()
