"""Single path for every backend call (ADR-0006).

Walking skeleton: identity injection, a per-call deadline, error mapping and timing logs.
Retries, circuit breaker and fault injection come in the depth phase.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping

import httpx

log = logging.getLogger("servicing.gateway")


class BackendError(Exception):
    """A backend system was unreachable, timed out or failed."""

    def __init__(self, system: str, reason: str):
        super().__init__(f"{system}: {reason}")
        self.system = system
        self.reason = reason


class NotFound(BackendError):
    """The record doesn't exist or doesn't belong to this customer (indistinguishable by design)."""


class Gateway:
    def __init__(self, clients: Mapping[str, httpx.AsyncClient], timeout_s: float):
        self._clients = clients
        self._timeout_s = timeout_s

    async def get_json(self, system: str, path: str, *, customer_id: str) -> dict:
        client = self._clients[system]
        start = time.perf_counter()
        outcome = "ok"
        try:
            # asyncio.timeout rather than httpx's timeout: it also bounds in-process (ASGI) calls.
            async with asyncio.timeout(self._timeout_s):
                resp = await client.get(path, headers={"X-Customer-Id": customer_id})
        except TimeoutError:
            outcome = "timeout"
            raise BackendError(system, f"timed out after {self._timeout_s}s") from None
        except httpx.HTTPError as exc:
            outcome = "transport_error"
            raise BackendError(system, f"transport error: {type(exc).__name__}") from exc
        finally:
            ms = (time.perf_counter() - start) * 1000
            log.info("backend_call system=%s path=%s outcome=%s ms=%.1f", system, path, outcome, ms)

        if resp.status_code == 404:
            raise NotFound(system, f"not found: {path}")
        if resp.status_code >= 400:
            raise BackendError(system, f"HTTP {resp.status_code}")
        return resp.json()
