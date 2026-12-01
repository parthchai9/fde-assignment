"""Typed adapter for Policy Knowledge. Clauses change rarely, so a last good copy may be served
when the system is down; the result says so and when it was fetched (ADR-0006)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from servicing.gateway.core import CallContext, Gateway

SYSTEM = "policy"


class Clause(BaseModel):
    clause_id: str
    title: str
    text: str
    params: dict[str, Any]  # typed by the rule that reads them (servicing.rules)
    effective_from: date
    version: str
    synthetic: bool
    fetched_at: datetime
    stale: bool = False


class PolicyAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def clause(self, ctx: CallContext, clause_id: str) -> Clause:
        fetched = await self._gw.get_json(SYSTEM, f"/clauses/{clause_id}", ctx, stale_ok=True)
        return Clause.model_validate({**fetched.data, "fetched_at": fetched.fetched_at, "stale": fetched.stale})
