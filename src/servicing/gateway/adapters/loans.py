"""Typed adapter for Loan Management: HTTP JSON in, pydantic models out."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel

from servicing.gateway.core import Gateway, NotFound

SYSTEM = "loans"


class Loan(BaseModel):
    loan_id: str
    product: str
    outstanding_principal: float
    annual_rate_pct: float
    remaining_months: int
    current_emi: float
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


class LoansAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def primary_loan(self, customer_id: str) -> Loan:
        data = await self._gw.get_json(SYSTEM, "/loans", customer_id=customer_id)
        loans = [Loan.model_validate(x) for x in data["loans"]]
        if not loans:
            raise NotFound(SYSTEM, "customer has no loans")
        return loans[0]

    async def rate_history(self, customer_id: str, loan_id: str) -> RateHistory:
        data = await self._gw.get_json(SYSTEM, f"/loans/{loan_id}/rate-history", customer_id=customer_id)
        return RateHistory.model_validate(data)
