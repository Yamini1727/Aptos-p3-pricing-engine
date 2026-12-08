"""End-to-end: spec worked examples f (replay) and g (once per 30 days across
branches), plus the order lifecycle and returns through the real API + Postgres."""

import json
import threading
from pathlib import Path
from uuid import uuid4

WORKED = Path(__file__).parent.parent / "golden" / "worked"
SHIRT = {"sku": "shirt", "category": "apparel", "unit_price": 2000, "qty": 1}
LIMITED = [
    {
        "id": "L",
        "benefit": {"type": "percent_off", "bp": 3000, "match": {"skus": ["shirt"]}},
        "conditions": {"once_per_30_days": True},
    },
]


def worked(name: str) -> dict:
    return json.loads((WORKED / name).read_text())


def applied(body: dict) -> list[str]:
    return [a["rule"] for a in body["trace"]["applied"]]


def test_health_names_each_replica(api1, api2):
    assert api1.get("/health").json()["replica"] == "api1"
    assert api2.get("/health").json()["replica"] == "api2"


def test_f_replay_uses_the_quote_version_after_a_new_publish(api1, api2, publish):
    case = worked("a_bxgy_vs_percent.json")
    old = publish(case["ruleset"]["rules"])
    quote = api1.post("/quotes", json={"cart": case["cart"]}).json()
    assert (quote["version"], quote["total"]) == (old, 3400)

    new = publish([{"id": "Y", "benefit": {"type": "percent_off", "bp": 1000, "match": {"skus": ["shirt"]}}}])
    assert new > old
    fresh = api2.post("/quotes", json={"cart": case["cart"]}).json()
    assert (fresh["version"], fresh["total"]) == (new, 4600)  # the new rules really are live

    replay = api2.get(f"/quotes/{quote['quote_id']}/replay").json()  # other replica
    assert replay["matches"] is True
    assert replay["version"] == old
    assert replay["replayed"]["total"] == 3400
    assert replay["replayed"]["trace"] == quote["trace"]


def _race(calls):
    """Run the calls at the same moment (barrier), return their responses in order."""
    barrier, results = threading.Barrier(len(calls)), [None] * len(calls)

    def run(i, call):
        barrier.wait()
        results[i] = call()

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_g_once_per_30_days_two_branches_same_second(api1, api2, publish):
    publish(LIMITED)
    for _ in range(5):
        customer = f"cust-{uuid4()}"
        q1 = api1.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
        q2 = api2.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
        assert applied(q1) == applied(q2) == ["L"]  # both branches see the offer as available

        r1, r2 = _race(
            [
                lambda q=q1: api1.post("/orders", json={"quote_id": q["quote_id"]}),
                lambda q=q2: api2.post("/orders", json={"quote_id": q["quote_id"]}),
            ]
        )
        assert r1.status_code == r2.status_code == 201
        orders = [r1.json(), r2.json()]
        winners = [o for o in orders if applied(o) == ["L"]]
        losers = [o for o in orders if applied(o) == []]
        assert len(winners) == 1 and len(losers) == 1
        assert winners[0]["total"] == 1400 and losers[0]["total"] == 2000
        assert losers[0]["repriced"] is True
        assert losers[0]["trace"]["rejected"] == [{"rule": "L", "reason": "limit_already_used"}]

        assert api1.post(f"/orders/{winners[0]['order_id']}/confirm").status_code == 200
        again = api2.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
        assert again["trace"]["rejected"] == [{"rule": "L", "reason": "limit_already_used"}]


def test_cancel_releases_the_offer(api1, api2, publish):
    publish(LIMITED)
    customer = f"cust-{uuid4()}"
    first = api1.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
    order = api1.post("/orders", json={"quote_id": first["quote_id"]}).json()
    held = api2.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
    assert held["trace"]["rejected"] == [{"rule": "L", "reason": "limit_already_used"}]  # reserved

    assert api1.post(f"/orders/{order['order_id']}/cancel").status_code == 200
    after = api2.post("/quotes", json={"cart": {"lines": [SHIRT]}, "customer_id": customer}).json()
    assert applied(after) == ["L"]


def test_d_e_order_returns_refund_what_was_paid(api1, publish):
    case = worked("d_order_spread.json")
    publish(case["ruleset"]["rules"])
    quote = api1.post("/quotes", json={"cart": case["cart"]}).json()
    order = api1.post("/orders", json={"quote_id": quote["quote_id"]}).json()
    assert [ln["discount"] for ln in order["lines"]] == [333, 333, 334]

    oid = order["order_id"]
    assert api1.post(f"/orders/{oid}/returns", json={"sku": "c", "qty": 1}).status_code == 409  # not confirmed
    assert api1.post(f"/orders/{oid}/confirm").status_code == 200
    refund = api1.post(f"/orders/{oid}/returns", json={"sku": "c", "qty": 1})
    assert refund.status_code == 201 and refund.json()["refund"] == 666
    assert api1.post(f"/orders/{oid}/returns", json={"sku": "c", "qty": 1}).status_code == 409  # nothing left


def test_partial_returns_add_up_to_paid(api1, publish):
    publish([{"id": "O", "benefit": {"type": "order_fixed_off", "amount": 1000}}])
    cart = {"lines": [{"sku": "a", "category": "m", "unit_price": 1000, "qty": 3}, SHIRT]}
    quote = api1.post("/quotes", json={"cart": cart}).json()
    order = api1.post("/orders", json={"quote_id": quote["quote_id"]}).json()
    oid, paid = order["order_id"], order["lines"][0]["paid"]
    api1.post(f"/orders/{oid}/confirm")
    refunds = [api1.post(f"/orders/{oid}/returns", json={"sku": "a", "qty": 1}).json()["refund"] for _ in range(3)]
    assert sum(refunds) == paid


def test_bad_input_is_rejected(api1, publish):
    assert api1.post("/rulesets", json={"rules": [{"id": "X", "benefit": {"type": "nope"}}]}).status_code == 422
    assert api1.post("/rulesets/999999/publish").status_code == 404
    publish(LIMITED)
    dup = {"lines": [SHIRT, {**SHIRT, "unit_price": 1}]}
    assert api1.post("/quotes", json={"cart": dup}).status_code == 422
    quote = api1.post("/quotes", json={"cart": {"lines": [SHIRT]}}).json()
    assert api1.post("/orders", json={"quote_id": quote["quote_id"]}).status_code == 201
    assert api1.post("/orders", json={"quote_id": quote["quote_id"]}).status_code == 409  # one order per quote


def test_simulation_compares_a_draft_with_the_live_rules(api1, api2, publish):
    publish([{"id": "Y", "benefit": {"type": "percent_off", "bp": 1000, "match": {"skus": ["shirt"]}}}])
    for _ in range(3):
        assert api1.post("/quotes", json={"cart": {"lines": [SHIRT]}}).status_code == 201
    draft = [{"id": "Y2", "benefit": {"type": "percent_off", "bp": 2500, "match": {"skus": ["shirt"]}}}]
    sim = api2.post("/simulations", json={"rules": draft, "sample": 3}).json()
    # live: 10% of 2000 -> 1800; draft: 25% -> 1500; 3 carts
    assert (sim["carts"], sim["changed"]) == (3, 3)
    assert (sim["revenue_live"], sim["revenue_draft"], sim["revenue_delta"]) == (5400, 4500, -900)
    assert sim["rule_use_in_draft"] == {"Y2": 3}
    active = api2.get("/rulesets/active").json()
    assert [r["id"] for r in active["rules"]] == ["Y"]  # the draft was not published
    assert api2.post("/simulations", json={"rules": [{"id": "bad", "benefit": {}}]}).status_code == 422
