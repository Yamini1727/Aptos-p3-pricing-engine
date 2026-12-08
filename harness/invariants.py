"""Invariant checker: reads Postgres directly and checks that the money adds up.

Each check prints PASS/FAIL with how many rows it looked at; exit code 1 on any
FAIL. Run it after a load or chaos run:  python -m harness.invariants [--out file.json]
"""

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.engine import compile_ruleset, price
from app.engine.pricing import trace_hash

DB = os.environ.get("DATABASE_URL", "postgresql://pricing:pricing@localhost:5432/pricing")


class Checks:
    def __init__(self):
        self.results = []

    def check(self, name: str, checked: int, failures: list) -> None:
        self.results.append({"check": name, "checked": checked, "failures": len(failures), "examples": failures[:3]})
        status = "PASS" if not failures else "FAIL"
        print(f"{status}  {name:<48} checked={checked:<7} failures={len(failures)}")
        for example in failures[:3]:
            print(f"      e.g. {example}")


def quote_checks(conn, checks: Checks) -> None:
    rulesets = {}
    for row in conn.execute("SELECT version, doc FROM rule_sets"):
        rulesets[row["version"]] = compile_ruleset({"version": row["version"], **row["doc"]})
    money, units, groups, hashes, versions, replays, truncated = [], [], [], [], [], [], []
    rows = conn.execute("SELECT * FROM quotes").fetchall()
    for q in rows:
        res, qid = q["result"], str(q["id"])
        lines, applied = res["lines"], res["trace"]["applied"]
        if not (
            sum(ln["paid"] for ln in lines) == res["total"] == q["total"]
            and all(ln["paid"] == ln["amount"] - ln["discount"] for ln in lines)
            and all(0 <= ln["discount"] <= ln["amount"] for ln in lines)
            and all(ln["discount"] == ln["item_discount"] + ln["order_discount"] for ln in lines)
            and res["subtotal"] - res["total"] == sum(a["saving"] for a in applied)
            and res["subtotal"] == sum(ln["amount"] for ln in lines)
        ):
            money.append(qid)
        stackable = {r.id for r in rulesets[q["version"]].rules if r.stackable}
        all_units = [u for a in applied if a["rule"] not in stackable for u in a["units"]]
        if len(all_units) != len(set(all_units)):
            units.append(qid)
        group_of = {r.id: r.group for r in rulesets[q["version"]].rules}
        used = [group_of[a["rule"]] for a in applied if group_of[a["rule"]]]
        if len(used) != len(set(used)):
            groups.append(qid)
        if trace_hash(res["trace"]) != q["trace_hash"] or res["trace_hash"] != q["trace_hash"]:
            hashes.append(qid)
        if not (res["version"] == res["trace"]["version"] == q["version"]):
            versions.append(qid)
        if res["trace"].get("search_truncated"):
            truncated.append(qid)
        again = price(q["cart"], rulesets[q["version"]], q["customer_ctx"], q["priced_at"])
        if (again["total"], again["trace_hash"]) != (q["total"], q["trace_hash"]):
            replays.append(qid)
    checks.check("quote: money adds up", len(rows), money)
    checks.check("quote: each unit used by at most one main rule", len(rows), units)
    checks.check("quote: at most one rule per exclusivity group", len(rows), groups)
    checks.check("quote: trace hash matches trace", len(rows), hashes)
    checks.check("quote: one version per quote", len(rows), versions)
    checks.check("quote: offline replay identical", len(rows), replays)
    checks.check("quote: search never truncated", len(rows), truncated)


def order_checks(conn, checks: Checks) -> None:
    orders = conn.execute(
        """SELECT o.*, q.total AS quote_total, (SELECT sum(paid) FROM order_lines l WHERE l.order_id = o.id) AS paid
           FROM orders o JOIN quotes q ON q.id = o.quote_id"""
    ).fetchall()
    money = [str(o["id"]) for o in orders if o["paid"] != o["total"] or o["result"]["total"] != o["total"]]
    # a lost claim only removes options, so an order can never be cheaper than its quote
    cheaper = [str(o["id"]) for o in orders if o["total"] < o["quote_total"]]
    checks.check("order: lines add up to order total", len(orders), money)
    checks.check("order: never cheaper than its quote", len(orders), cheaper)

    lines = conn.execute(
        """SELECT l.*, o.status, coalesce(r.refund, 0) AS refund_sum, coalesce(r.qty, 0) AS return_qty
           FROM order_lines l JOIN orders o ON o.id = l.order_id
           LEFT JOIN (SELECT order_id, line_no, sum(refund) AS refund, sum(qty) AS qty
                      FROM returns GROUP BY order_id, line_no) r USING (order_id, line_no)"""
    ).fetchall()
    bad = [
        f"{ln['order_id']}#{ln['line_no']}"
        for ln in lines
        if ln["refund_sum"] != ln["refunded"]
        or ln["return_qty"] != ln["returned_qty"]
        or ln["refunded"] > ln["paid"]
        or (ln["returned_qty"] == ln["qty"] and ln["refunded"] != ln["paid"])
        or (ln["returned_qty"] and ln["status"] != "CONFIRMED")
    ]
    checks.check("returns: refunds add up, never above paid", len(lines), bad)


def offer_checks(conn, checks: Checks) -> None:
    confirmed = conn.execute(
        "SELECT id, customer_id, claimed, confirmed_at FROM orders WHERE status = 'CONFIRMED' AND claimed <> '{}'"
    ).fetchall()
    uses = defaultdict(list)
    for o in confirmed:
        for rule in o["claimed"]:
            uses[(o["customer_id"], rule)].append(o["confirmed_at"])
    too_often = [
        f"{customer}/{rule}"
        for (customer, rule), times in uses.items()
        if any(b - a < timedelta(days=30) for a, b in zip(sorted(times), sorted(times)[1:], strict=False))
    ]
    checks.check("offers: once per 30 days per customer", len(uses), too_often)

    claims = conn.execute(
        "SELECT c.*, o.status AS order_status, o.claimed FROM offer_claims c LEFT JOIN orders o ON o.id = c.order_id"
    ).fetchall()
    orphan = [
        f"{c['customer_id']}/{c['rule_id']}"
        for c in claims
        if c["order_status"] is None
        or c["rule_id"] not in c["claimed"]
        or (c["status"] == "REDEEMED" and c["order_status"] != "CONFIRMED")
        or (c["status"] == "RESERVED" and c["order_status"] != "RESERVED")
    ]
    checks.check("offers: every claim belongs to a live order", len(claims), orphan)
    held = Counter((o["customer_id"], r) for o in confirmed for r in o["claimed"])
    redeemed = {(c["customer_id"], c["rule_id"]) for c in claims if c["status"] == "REDEEMED"}
    missing = [f"{k[0]}/{k[1]}" for k in held if k not in redeemed]
    checks.check("offers: confirmed offer has a redeemed claim", len(held), missing)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    args = parser.parse_args()
    checks = Checks()
    with psycopg.connect(DB, row_factory=dict_row) as conn:
        quote_checks(conn, checks)
        order_checks(conn, checks)
        offer_checks(conn, checks)
    failed = sum(1 for r in checks.results if r["failures"])
    print(f"\n{len(checks.results) - failed}/{len(checks.results)} invariants hold")
    if args.out:
        Path(args.out).write_text(json.dumps(checks.results, indent=2, default=str) + "\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
