"""Typed adapter for Loan Management: HTTP JSON in, pydantic models out.

Balances and rates are never served from a cached copy (ADR-0006): stale_ok stays off.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from servicing.gateway.core import CallContext, Gateway, NotFound

SYSTEM = "loans"


class Loan(BaseModel):
    loan_id: str
    product: str
    rate_type: Literal["floating", "fixed"]
    borrower_type: Literal["individual", "non_individual"]
    outstanding_principal: float
    annual_rate_pct: float
    remaining_months: int
    current_emi: float
    disbursed_on: date
    next_emi_date: date
    as_of: datetime


class RateChange(BaseModel):
    effective: date
    annual_rate_pct: float
    emi: float
    reason: str


class RateHistory(BaseModel):
    loan_id: str
    changes: list[RateChange]
    as_of: datetime


class ForeclosureQuote(BaseModel):
    loan_id: str
    quote_date: date
    valid_until: date
    principal_outstanding: float
    interest_accrued: float
    interest_days: int
    as_of: datetime


class LoansAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def primary_loan(self, ctx: CallContext) -> Loan:
        fetched = await self._gw.get_json(SYSTEM, "/loans", ctx)
        loans = [Loan.model_validate(x) for x in fetched.data["loans"]]
        if not loans:
            raise NotFound(SYSTEM, "customer has no loans")
        return loans[0]

    async def rate_history(self, ctx: CallContext, loan_id: str) -> RateHistory:
        fetched = await self._gw.get_json(SYSTEM, f"/loans/{loan_id}/rate-history", ctx)
        return RateHistory.model_validate(fetched.data)

    async def foreclosure_quote(self, ctx: CallContext, loan_id: str) -> ForeclosureQuote:
        fetched = await self._gw.get_json(SYSTEM, f"/loans/{loan_id}/foreclosure-quote", ctx)
        return ForeclosureQuote.model_validate(fetched.data)
