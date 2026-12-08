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


@pytest.fixture
def publish(api1, api2):
    """Store + publish a rule set, wait until BOTH replicas serve it; return its version."""

    def _publish(rules: list[dict]) -> int:
        created = api1.post("/rulesets", json={"rules": rules})
        assert created.status_code == 201, created.text
        version = created.json()["version"]
        assert api1.post(f"/rulesets/{version}/publish").status_code == 200
        deadline = time.monotonic() + 5
        while api2.get("/health").json()["active_version"] != version:
            assert time.monotonic() < deadline, "api2 did not pick up the new version within 5 s"
            time.sleep(0.1)
        return version

    return _publish
