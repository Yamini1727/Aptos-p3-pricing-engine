"""Bad input always gets a clear 4xx (status + a `detail` message), never a 5xx."""

import json
from uuid import uuid4

import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.integration.conftest import API1, publish_rules

LINE = {"sku": "shirt", "category": "apparel", "unit_price": 2000, "qty": 1}
PCT = {"id": "P", "benefit": {"type": "percent_off", "bp": 1000, "match": {"skus": ["shirt"]}}}
NO_ID = str(uuid4())


def cart(**changes) -> dict:
    return {"cart": {"lines": [{**LINE, **changes}]}}


BAD = [
    # rule sets
    ("POST", "/rulesets", {"rules": "x"}, 422),
    ("POST", "/rulesets", {}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "id": "a\u0000"}]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "note": float("nan")}]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "benefit": {**PCT["benefit"], "bp": 10001}}]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "benefit": {**PCT["benefit"], "bp": 10.5}}]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "id": "x" * 201}]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "priority": 10**30}]}, 422),
    (
        "POST",
        "/rulesets",
        {"rules": [{"id": "F", "benefit": {"type": "fixed_off", "amount": 10**12, "match": {"skus": ["a"]}}}]},
        422,
    ),
    (
        "POST",
        "/rulesets",
        {
            "rules": [
                {
                    "id": "B",
                    "benefit": {
                        "type": "buy_x_get_y",
                        "buy": {"match": {"skus": ["a"]}, "qty": 6},
                        "get": {"match": {"skus": ["a"]}, "qty": 1},
                    },
                }
            ]
        },
        422,
    ),
    (
        "POST",
        "/rulesets",
        {
            "rules": [
                {
                    "id": "B",
                    "benefit": {
                        "type": "bundle_price",
                        "price": 1,
                        "items": [{"match": {"skus": [f"s{i}"]}, "qty": 1} for i in range(5)],
                    },
                }
            ]
        },
        422,
    ),
    ("POST", "/rulesets", {"rules": [PCT, PCT]}, 422),
    ("POST", "/rulesets", {"rules": [{**PCT, "stackable": True, "exclusivity_group": "G"}]}, 422),
    ("POST", "/rulesets/0/publish", None, 422),
    ("POST", "/rulesets/abc/publish", None, 422),
    ("POST", "/rulesets/99999999999/publish", None, 422),
    ("POST", "/rulesets/2147483647/publish", None, 404),
    # quotes
    ("POST", "/quotes", {}, 422),
    ("POST", "/quotes", {"cart": []}, 422),
    ("POST", "/quotes", {"cart": {"lines": "x"}}, 422),
    ("POST", "/quotes", cart(sku="a\u0000"), 422),
    ("POST", "/quotes", cart(sku=""), 422),
    ("POST", "/quotes", cart(unit_price=10**12), 422),
    ("POST", "/quotes", cart(unit_price=-1), 422),
    ("POST", "/quotes", cart(unit_price=19.99), 422),
    ("POST", "/quotes", cart(qty=0), 422),
    ("POST", "/quotes", cart(qty=501), 422),
    ("POST", "/quotes", {"cart": {"lines": [{**LINE, "sku": f"s{i}"} for i in range(201)]}}, 422),
    ("POST", "/quotes", {**cart(), "customer_id": ""}, 422),
    ("POST", "/quotes", {**cart(), "customer_id": "c\u0000"}, 422),
    ("POST", "/quotes", {**cart(), "customer_id": "x" * 201}, 422),
    ("GET", "/quotes/not-a-uuid", None, 422),
    ("GET", f"/quotes/{NO_ID}", None, 404),
    ("GET", f"/quotes/{NO_ID}/replay", None, 404),
    # orders and returns
    ("POST", "/orders", {"quote_id": "nope"}, 422),
    ("POST", "/orders", {"quote_id": NO_ID}, 404),
    ("POST", f"/orders/{NO_ID}/confirm", None, 404),
    ("POST", f"/orders/{NO_ID}/cancel", None, 404),
    ("GET", f"/orders/{NO_ID}", None, 404),
    ("POST", f"/orders/{NO_ID}/returns", {"sku": "a", "qty": 1}, 404),
    ("POST", f"/orders/{NO_ID}/returns", {"sku": "a", "qty": 0}, 422),
    ("POST", f"/orders/{NO_ID}/returns", {"sku": "a\u0000", "qty": 1}, 422),
    ("POST", f"/orders/{NO_ID}/returns", {"sku": "a", "qty": 10**9}, 422),
    # simulation, routing
    ("POST", "/simulations", {"rules": [], "sample": 0}, 422),
    ("POST", "/simulations", {"rules": [{"id": "x"}]}, 422),
    ("GET", "/no-such-path", None, 404),
    ("DELETE", "/quotes", None, 405),
]


@pytest.fixture(scope="module", autouse=True)
def live_rules(api1, api2):
    publish_rules(api1, api2, [PCT])  # so /quotes reaches pricing instead of "no rule set yet"


@pytest.mark.parametrize(("method", "path", "body", "status"), BAD, ids=lambda v: str(v)[:40])
def test_bad_request_gets_a_clear_4xx(api1, method, path, body, status):
    content = None if body is None else json.dumps(body).encode()  # json.dumps keeps NaN, like a sloppy client
    r = api1.request(method, path, content=content, headers={"content-type": "application/json"})
    assert r.status_code == status, r.text
    assert r.json()["detail"], "the error must say what is wrong"


@pytest.mark.parametrize("raw", [b"", b"{", b"not json", b"[" * 50_000 + b"]" * 50_000, b'{"cart": 1e999}'])
def test_unparseable_bodies(api1, raw):
    r = api1.post("/quotes", content=raw, headers={"content-type": "application/json"})
    assert 400 <= r.status_code < 500, r.text


json_st = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**70), 2**70) | st.floats() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=12,
)
weird = st.one_of(json_st, st.sampled_from(["", "\u0000", "shirt", "apparel", 0, -1, 10**20, 1.5, float("nan")]))
line_st = st.dictionaries(st.sampled_from(["sku", "category", "unit_price", "qty"]), weird, max_size=4)
rule_st = st.fixed_dictionaries(
    {
        "id": weird,
        "benefit": st.fixed_dictionaries(
            {
                "type": st.sampled_from(
                    ["percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "order_fixed_off", "x"]
                )
            },
            optional={
                "bp": weird,
                "amount": weird,
                "price": weird,
                "match": weird,
                "buy": weird,
                "get": weird,
                "items": weird,
            },
        ),
    },
    optional={"priority": weird, "exclusivity_group": weird, "stackable": weird, "conditions": weird},
)
FUZZ = settings(max_examples=150, deadline=None, suppress_health_check=list(HealthCheck))


def _never_5xx(path: str, body) -> None:
    r = httpx.post(
        f"{API1}{path}", content=json.dumps(body).encode(), headers={"content-type": "application/json"}, timeout=10
    )
    assert r.status_code < 500, (path, body, r.status_code, r.text)


@FUZZ
@given(body=json_st)
def test_fuzz_any_json_never_5xx(api1, body):
    for path in ("/quotes", "/rulesets", "/simulations", "/orders"):
        _never_5xx(path, body)


@FUZZ
@given(lines=st.lists(line_st, max_size=4), customer=weird)
def test_fuzz_almost_valid_carts_never_5xx(api1, lines, customer):
    _never_5xx("/quotes", {"cart": {"lines": lines}, "customer_id": customer})


@FUZZ
@given(rules=st.lists(rule_st, max_size=3))
def test_fuzz_almost_valid_rules_never_5xx(api1, rules):
    _never_5xx("/rulesets", {"rules": rules})
    _never_5xx("/simulations", {"rules": rules, "sample": 5})
