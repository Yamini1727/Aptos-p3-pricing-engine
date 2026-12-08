"""Integration tests run against the live stack: `docker compose up -d --build` first.
They publish rule sets, so they change the active version: don't run them during a load test."""

import os
import time

import httpx
import pytest

API1 = os.environ.get("API1", "http://localhost:8001")
API2 = os.environ.get("API2", "http://localhost:8002")


def _up(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="session")
def api1():
    if not (_up(API1) and _up(API2)):
        pytest.skip("stack not running (docker compose up -d --build)")
    with httpx.Client(base_url=API1, timeout=10) as client:
        yield client


@pytest.fixture(scope="session")
def api2(api1):
    with httpx.Client(base_url=API2, timeout=10) as client:
        yield client


def publish_rules(api1: httpx.Client, api2: httpx.Client, rules: list[dict]) -> int:
    """Store + publish a rule set, wait until every worker of BOTH replicas serves it; return its version."""
    created = api1.post("/rulesets", json={"rules": rules})
    assert created.status_code == 201, created.text
    version = created.json()["version"]
    assert api1.post(f"/rulesets/{version}/publish").status_code == 200
    deadline = time.monotonic() + 5
    while api2.get("/health").json()["active_version"] != version:
        assert time.monotonic() < deadline, "api2 did not pick up the new version within 5 s"
        time.sleep(0.1)
    # /health answers from one worker; each replica runs 2, each polling every 1 s on its own.
    time.sleep(1.1)
    return version


@pytest.fixture
def publish(api1, api2):
    return lambda rules: publish_rules(api1, api2, rules)
