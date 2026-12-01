"""Typed adapter for the CRM. Contact details are personal data: the full values stay here,
and callers get only what a customer would recognise (last digits) (ADR-0008)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from servicing.gateway.core import CallContext, Gateway

SYSTEM = "crm"


class Product(BaseModel):
    type: str  # e.g. "home_loan", "credit_card": selects the workflow pack (ADR-0007)
    account_id: str


class CustomerProfile(BaseModel):
    customer_id: str
    name: str
    segment: str
    mobile: str = Field(repr=False)
    email: str = Field(repr=False)
    mandate_account: str = Field(repr=False)
    products: list[Product]
    as_of: datetime

    @property
    def mobile_last4(self) -> str:
        return self.mobile[-4:]

    @property
    def mandate_last4(self) -> str:
        return self.mandate_account[-4:]


class CrmAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def profile(self, ctx: CallContext) -> CustomerProfile:
        fetched = await self._gw.get_json(SYSTEM, "/customers/me", ctx)
        return CustomerProfile.model_validate(fetched.data)
