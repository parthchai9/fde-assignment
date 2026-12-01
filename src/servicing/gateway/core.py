"""Single path for every backend call (ADR-0006).

Per call: identity injection, a timeout capped by the turn's remaining time budget, one
retry with jitter for retryable read failures, a per-system circuit breaker, an optional
last-good copy for slow-changing data, and a timing record.

Writes (actions) are never retried here. A write whose reply is lost raises OutcomeUnknown:
the caller looks the request up by its idempotency key instead of sending it again.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from servicing.gateway.breaker import CircuitBreaker

log = logging.getLogger("servicing.gateway")

MAX_READ_ATTEMPTS = 2
RETRY_JITTER_S = (0.05, 0.15)
MIN_CALL_BUDGET_S = 0.05  # don't start a call with less time than this left in the turn


class BackendError(Exception):
    """A backend system was unreachable, timed out, failed, or is blocked by its breaker."""

    retryable = True

    def __init__(self, system: str, reason: str):
        super().__init__(f"{system}: {reason}")
        self.system = system
        self.reason = reason


class NotFound(BackendError):
    """The record doesn't exist or doesn't belong to this customer (indistinguishable by design)."""

    retryable = False


class Rejected(BackendError):
    """The backend refused the request (4xx other than 404): retrying won't help."""

    retryable = False


class CircuitOpen(BackendError):
    retryable = False


class DeadlineExceeded(BackendError):
    retryable = False


class OutcomeUnknown(BackendError):
    """A write was sent but no reply came back: it may or may not have been applied."""

    retryable = False


@dataclass(frozen=True)
class CallContext:
    """Who is asking and by when the whole turn must be done (monotonic clock)."""

    customer_id: str
    deadline: float

    @classmethod
    def with_budget(cls, customer_id: str, seconds: float) -> CallContext:
        return cls(customer_id, time.monotonic() + seconds)


@dataclass(frozen=True)
class Fetched:
    data: dict[str, Any]
    fetched_at: datetime
    stale: bool = False  # True: served from the last good copy because the live call failed


@dataclass(frozen=True)
class CallRecord:
    at: str
    system: str
    path: str
    attempt: int
    outcome: str
    ms: float
    breaker: str


class Gateway:
    def __init__(
        self,
        clients: Mapping[str, httpx.AsyncClient],
        *,
        call_timeout_s: float,
        breaker_factory: Callable[[], CircuitBreaker] = CircuitBreaker,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._clients = clients
        self._call_timeout_s = call_timeout_s
        self._breakers = {system: breaker_factory() for system in clients}
        self._rng = rng or random.Random()
        self._clock = clock
        self._last_good: dict[tuple[str, str], Fetched] = {}
        self.recent_calls: deque[CallRecord] = deque(maxlen=200)

    def breaker_states(self) -> dict[str, str]:
        return {system: str(b.state) for system, b in self._breakers.items()}

    async def get_json(self, system: str, path: str, ctx: CallContext, *, stale_ok: bool = False) -> Fetched:
        """GET with retry. stale_ok: on failure, fall back to the last good copy (slow-changing data only,
        never balances or payment status)."""
        try:
            data = await self._get_with_retry(system, path, ctx)
        except BackendError as exc:
            # A wrong request (404, other 4xx) isn't an outage: never paper over it with a cached copy.
            unhealthy = not isinstance(exc, NotFound | Rejected)
            cached = self._last_good.get((system, path)) if stale_ok and unhealthy else None
            if cached is not None:
                log.warning(
                    "serving last good copy system=%s path=%s from=%s cause=%s",
                    system,
                    path,
                    cached.fetched_at.isoformat(),
                    exc.reason,
                )
                return Fetched(cached.data, cached.fetched_at, stale=True)
            raise
        fetched = Fetched(data, datetime.now(UTC))
        if stale_ok:
            self._last_good[(system, path)] = fetched
        return fetched

    async def post_json(
        self, system: str, path: str, body: dict[str, Any], ctx: CallContext, *, idempotency_key: str
    ) -> dict[str, Any]:
        """Send a write once. Raises OutcomeUnknown if it may have been applied without a reply."""
        timeout_s = self._admit(system, path, ctx, attempt=1)
        headers = {"X-Customer-Id": ctx.customer_id, "Idempotency-Key": idempotency_key}
        return await self._attempt(
            system, "POST " + path, timeout_s, 1, lambda c: c.post(path, json=body, headers=headers), write=True
        )

    def _admit(self, system: str, path: str, ctx: CallContext, attempt: int) -> float:
        """Check the breaker and the turn's deadline; return this attempt's timeout."""
        breaker = self._breakers[system]
        if not breaker.allow():
            self._record(system, path, attempt, "circuit_open", 0.0)
            raise CircuitOpen(system, "circuit open after repeated failures")
        remaining = ctx.deadline - self._clock()
        if remaining < MIN_CALL_BUDGET_S:
            breaker.abandon()
            self._record(system, path, attempt, "deadline", 0.0)
            raise DeadlineExceeded(system, "turn time budget used up")
        return min(self._call_timeout_s, remaining)

    async def _get_with_retry(self, system: str, path: str, ctx: CallContext) -> dict[str, Any]:
        breaker = self._breakers[system]
        headers = {"X-Customer-Id": ctx.customer_id}
        for attempt in range(1, MAX_READ_ATTEMPTS + 1):
            timeout_s = self._admit(system, path, ctx, attempt)
            try:
                return await self._attempt(system, path, timeout_s, attempt, lambda c: c.get(path, headers=headers))
            except BackendError as exc:
                last_attempt = attempt == MAX_READ_ATTEMPTS
                if not exc.retryable or last_attempt or breaker.state != "closed":
                    raise
                await asyncio.sleep(self._rng.uniform(*RETRY_JITTER_S))
        raise AssertionError("unreachable")

    async def _attempt(
        self,
        system: str,
        path: str,
        timeout_s: float,
        attempt: int,
        send: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
        *,
        write: bool = False,
    ) -> dict:
        breaker = self._breakers[system]
        start = time.perf_counter()
        outcome = "ok"
        try:
            # asyncio.timeout rather than httpx's timeout: it also bounds in-process (ASGI) calls.
            async with asyncio.timeout(timeout_s):
                resp = await send(self._clients[system])
        except TimeoutError:
            outcome = "timeout"
            breaker.record_failure()
            if write:
                raise OutcomeUnknown(system, f"no reply within {timeout_s:.2f}s") from None
            raise BackendError(system, f"timed out after {timeout_s:.2f}s") from None
        except httpx.ConnectError as exc:
            outcome = "transport_error"
            breaker.record_failure()  # never reached the system, so a write wasn't applied
            raise BackendError(system, f"could not connect: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            outcome = "transport_error"
            breaker.record_failure()
            if write:
                raise OutcomeUnknown(system, f"connection lost: {type(exc).__name__}") from exc
            raise BackendError(system, f"transport error: {type(exc).__name__}") from exc
        except asyncio.CancelledError:
            outcome = "cancelled"
            breaker.abandon()
            raise
        finally:
            if outcome != "ok":
                self._record(system, path, attempt, outcome, (time.perf_counter() - start) * 1000)

        ms = (time.perf_counter() - start) * 1000
        if resp.status_code >= 500:
            breaker.record_failure()
            self._record(system, path, attempt, f"http_{resp.status_code}", ms)
            raise BackendError(system, f"HTTP {resp.status_code}")
        breaker.record_success()  # the system answered; a 4xx is about the request, not its health
        self._record(system, path, attempt, "ok" if resp.status_code < 400 else f"http_{resp.status_code}", ms)
        if resp.status_code == 404:
            raise NotFound(system, f"not found: {path}")
        if resp.status_code >= 400:
            raise Rejected(system, f"HTTP {resp.status_code}: {_detail(resp)}")
        return resp.json()

    def _record(self, system: str, path: str, attempt: int, outcome: str, ms: float) -> None:
        record = CallRecord(
            at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            system=system,
            path=path,
            attempt=attempt,
            outcome=outcome,
            ms=round(ms, 1),
            breaker=str(self._breakers[system].state),
        )
        self.recent_calls.append(record)
        log.info("backend_call %s", " ".join(f"{k}={v}" for k, v in asdict(record).items() if k != "at"))


def _detail(resp: httpx.Response) -> str:
    """The backend's own reason for refusing, e.g. "dispute SR-10001 is already open"."""
    try:
        detail = resp.json().get("detail")
    except ValueError:
        return resp.text[:200]
    return detail if isinstance(detail, str) else str(detail)[:200]
