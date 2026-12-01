"""Typed adapter for Service Operations, including safe submission of actions (ADR-0006).

submit() sends a request once with its idempotency key. If the reply is lost, it looks the
request up by that key rather than sending it again, so the outcome is known, not guessed:
done (found), failed (confirmed not created), or unknown (the lookup failed too).
An error reply (4xx, 5xx) or an open breaker means the system didn't take the request.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel

from servicing.gateway.core import BackendError, CallContext, Gateway, NotFound, OutcomeUnknown

SYSTEM = "serviceops"
log = logging.getLogger("servicing.gateway")


class ServiceRequest(BaseModel):
    request_id: str
    type: str
    account_id: str
    params: dict[str, Any]
    status: str
    created_on: date
    details: dict[str, Any]


class Submission(BaseModel):
    status: Literal["done", "failed", "unknown"]
    request: ServiceRequest | None = None
    reason: str | None = None
    reconciled: bool = False  # the reply was lost and the outcome came from a lookup by key


class ServiceOpsAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def requests(self, ctx: CallContext) -> list[ServiceRequest]:
        fetched = await self._gw.get_json(SYSTEM, "/requests", ctx)
        return [ServiceRequest.model_validate(r) for r in fetched.data["requests"]]

    async def submit(
        self, ctx: CallContext, type_: str, account_id: str, params: dict[str, Any], idempotency_key: str
    ) -> Submission:
        body = {"type": type_, "account_id": account_id, "params": params}
        try:
            data = await self._gw.post_json(SYSTEM, "/requests", body, ctx, idempotency_key=idempotency_key)
            return Submission(status="done", request=ServiceRequest.model_validate(data))
        except OutcomeUnknown as exc:
            log.warning("action reply lost (%s); reconciling by key %s", exc.reason, idempotency_key)
            try:
                fetched = await self._gw.get_json(SYSTEM, f"/requests/by-key/{idempotency_key}", ctx)
            except NotFound:
                return Submission(status="failed", reason=f"{exc.reason}; confirmed not created", reconciled=True)
            except BackendError as lookup_exc:
                return Submission(status="unknown", reason=f"{exc.reason}; lookup failed: {lookup_exc.reason}")
            return Submission(status="done", request=ServiceRequest.model_validate(fetched.data), reconciled=True)
        except BackendError as exc:
            return Submission(status="failed", reason=exc.reason)
