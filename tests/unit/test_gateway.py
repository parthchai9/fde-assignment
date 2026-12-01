"""Gateway resilience against a scripted HTTP backend (httpx.MockTransport): retries, breaker, deadline,
last good copy. Each test counts the requests that actually reached the backend."""

import asyncio
import random

import httpx
import pytest

from servicing.gateway.breaker import CircuitBreaker
from servicing.gateway.core import (
    CallContext,
    CircuitOpen,
    DeadlineExceeded,
    Gateway,
    NotFound,
)


class Backend:
    """Replies with the next scripted status (repeating the last); counts requests."""

    def __init__(self, *statuses: int, delay_s: float = 0.0):
        self.statuses = list(statuses)
        self.delay_s = delay_s
        self.hits = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.hits += 1
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        status = self.statuses[min(self.hits, len(self.statuses)) - 1]
        return httpx.Response(status, json={"ok": status == 200, "customer": request.headers["X-Customer-Id"]})


def gateway_for(backend: Backend, *, call_timeout_s=1.0, threshold=3) -> Gateway:
    client = httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://sys")
    return Gateway(
        {"sys": client},
        call_timeout_s=call_timeout_s,
        breaker_factory=lambda: CircuitBreaker(threshold, cooldown_s=60),
        rng=random.Random(0),
    )


def ctx(budget_s=5.0) -> CallContext:
    return CallContext.with_budget("C001", budget_s)


async def test_identity_is_injected_by_the_gateway():
    backend = Backend(200)
    fetched = await gateway_for(backend).get_json("sys", "/x", ctx())
    assert fetched.data["customer"] == "C001" and not fetched.stale


async def test_a_transient_failure_is_retried_once():
    backend = Backend(503, 200)
    fetched = await gateway_for(backend).get_json("sys", "/x", ctx())
    assert fetched.data["ok"] and backend.hits == 2


async def test_gives_up_after_the_retry():
    backend = Backend(503, 503, 200)
    with pytest.raises(Exception, match="HTTP 503"):
        await gateway_for(backend).get_json("sys", "/x", ctx())
    assert backend.hits == 2


async def test_not_found_is_not_retried_and_does_not_trip_the_breaker():
    backend = Backend(404)
    gw = gateway_for(backend, threshold=1)
    for _ in range(3):
        with pytest.raises(NotFound):
            await gw.get_json("sys", "/x", ctx())
    assert backend.hits == 3 and gw.breaker_states()["sys"] == "closed"


async def test_open_breaker_fails_fast_without_calling_the_backend():
    backend = Backend(503)
    gw = gateway_for(backend, threshold=2)
    with pytest.raises(Exception, match="HTTP 503"):
        await gw.get_json("sys", "/x", ctx())  # two attempts: breaker opens
    assert gw.breaker_states()["sys"] == "open"
    hits = backend.hits
    with pytest.raises(CircuitOpen):
        await gw.get_json("sys", "/x", ctx())
    assert backend.hits == hits


async def test_call_timeout_is_capped_by_the_turn_budget():
    backend = Backend(200, delay_s=1.0)
    gw = gateway_for(backend, call_timeout_s=5.0)
    loop = asyncio.get_running_loop()
    start = loop.time()
    with pytest.raises(DeadlineExceeded):
        await gw.get_json("sys", "/x", ctx(budget_s=0.2))  # timeout at ~0.2 s, then no budget to retry
    assert loop.time() - start < 0.6


async def test_last_good_copy_is_served_when_the_backend_fails():
    backend = Backend(200, 503)
    gw = gateway_for(backend)
    first = await gw.get_json("sys", "/clause", ctx(), stale_ok=True)
    second = await gw.get_json("sys", "/clause", ctx(), stale_ok=True)
    assert second.stale and second.data == first.data and second.fetched_at == first.fetched_at


async def test_no_cached_copy_without_stale_ok():
    backend = Backend(200, 503)
    gw = gateway_for(backend)
    await gw.get_json("sys", "/balance", ctx())
    with pytest.raises(Exception, match="HTTP 503"):
        await gw.get_json("sys", "/balance", ctx())


async def test_calls_are_recorded_for_the_dev_panel():
    backend = Backend(503, 200)
    gw = gateway_for(backend)
    await gw.get_json("sys", "/x", ctx())
    assert [(c.attempt, c.outcome) for c in gw.recent_calls] == [(1, "http_503"), (2, "ok")]
