"""Typed adapter for Payments, for any account (loan or card). Payment status is never served
from a cached copy (ADR-0006)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from servicing.gateway.core import CallContext, Gateway

SYSTEM = "payments"


class Payment(BaseModel):
    payment_id: str
    account_id: str
    due_date: date
    amount: float
    paid_on: date | None  # for a failed debit, when it was later collected
    status: Literal["success", "failed"]
    failure_reason: str | None
    failure_text: str | None
    bounce_charge: float
    charge_status: Literal["paid", "outstanding"] | None
    recovered_on: date | None


class PaymentHistory(BaseModel):
    account_id: str
    business_date: date
    since: date
    payments: list[Payment]
    as_of: datetime

    @property
    def failed(self) -> list[Payment]:
        return [p for p in self.payments if p.status == "failed"]


class OutstandingCharges(BaseModel):
    account_id: str
    total: float
    as_of: datetime


class PaymentsAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def history(self, ctx: CallContext, account_id: str, months: int = 6) -> PaymentHistory:
        fetched = await self._gw.get_json(SYSTEM, f"/accounts/{account_id}/payments?months={months}", ctx)
        return PaymentHistory.model_validate(fetched.data)

    async def outstanding_charges(self, ctx: CallContext, account_id: str) -> OutstandingCharges:
        fetched = await self._gw.get_json(SYSTEM, f"/accounts/{account_id}/charges/outstanding", ctx)
        return OutstandingCharges.model_validate(fetched.data)
