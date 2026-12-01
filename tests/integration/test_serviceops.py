"""Service Operations writes: idempotent, never retried, and reconciled by key when a reply is lost (ADR-0006)."""

import pytest

from servicing.gateway.core import CallContext, Rejected
from servicing.mocks.faults import FaultProfile
from tests.conftest import make_backends

DISPUTE = {"payment_id": "PMT-7402", "due_date": "2026-09-05", "charge": 590}


def ctx(budget_s: float = 5.0) -> CallContext:
    return CallContext.with_budget("C001", budget_s)


async def post(backends, key: str, params: dict = DISPUTE) -> dict:
    body = {"type": "payment_dispute", "account_id": "HL-20931", "params": params}
    return await backends.gateway.post_json("serviceops", "/requests", body, ctx(), idempotency_key=key)


async def test_replaying_a_key_returns_the_original_request(backends):
    first = await post(backends, "k1")
    again = await post(backends, "k1")
    assert again["request_id"] == first["request_id"] and again["replayed"] is True
    assert len(await backends.serviceops.requests(ctx())) == 1


async def test_reusing_a_key_for_a_different_request_is_refused(backends):
    await post(backends, "k1")
    with pytest.raises(Rejected, match="different request"):
        await post(backends, "k1", {**DISPUTE, "charge": 1})


async def test_second_open_dispute_for_the_same_payment_is_refused(backends):
    first = await post(backends, "k1")
    with pytest.raises(Rejected, match=f"{first['request_id']} is already open"):
        await post(backends, "k2")


async def test_lost_reply_is_reconciled_by_key_without_resending():
    # Slow: the write commits, then takes longer than the call timeout to answer.
    backends, clients = await make_backends(latency_scale=0.25, call_timeout_s=0.3)
    backends.faults.set("serviceops", FaultProfile.SLOW)

    sub = await backends.serviceops.submit(ctx(), "payment_dispute", "HL-20931", DISPUTE, "k1")

    assert sub.status == "done" and sub.reconciled and sub.request.request_id == "SR-10001"
    writes = [c for c in backends.gateway.recent_calls if c.path.startswith("POST")]
    assert [(c.attempt, c.outcome) for c in writes] == [(1, "timeout")]  # sent once, never retried
    backends.faults.reset()
    assert len(await backends.serviceops.requests(ctx())) == 1
    for client in clients.values():
        await client.aclose()


async def test_system_down_means_failed_and_nothing_created(backends):
    backends.faults.set("serviceops", FaultProfile.DOWN)
    sub = await backends.serviceops.submit(ctx(), "payment_dispute", "HL-20931", DISPUTE, "k1")
    assert sub.status == "failed" and not sub.reconciled
    backends.faults.reset()
    assert await backends.serviceops.requests(ctx()) == []


async def test_outcome_stays_unknown_when_the_lookup_also_fails():
    backends, clients = await make_backends(latency_scale=0.25, call_timeout_s=0.3)
    backends.faults.set("serviceops", FaultProfile.SLOW)
    # The write uses up the turn's budget, so there's no time left to look it up.
    sub = await backends.serviceops.submit(ctx(budget_s=0.32), "payment_dispute", "HL-20931", DISPUTE, "k1")
    assert sub.status == "unknown" and sub.request is None
    for client in clients.values():
        await client.aclose()
