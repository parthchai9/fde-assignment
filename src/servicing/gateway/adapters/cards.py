"""Typed adapter for the Cards system (cards workflow). Statements and fees are never served
from a cached copy: a customer asking about their bill needs the current one (ADR-0006)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from servicing.gateway.core import CallContext, Gateway, NotFound

SYSTEM = "cards"

Category = Literal["purchases", "fees", "interest", "taxes"]


class Card(BaseModel):
    card_id: str
    product: str
    last4: str
    credit_limit: float
    as_of: datetime


class StatementLine(BaseModel):
    date: date
    description: str
    category: Category
    amount: float


class Statement(BaseModel):
    statement_id: str
    period_from: date
    period_to: date
    statement_date: date
    due_date: date
    lines: list[StatementLine]
    total_due: float


class Statements(BaseModel):
    card_id: str
    statements: list[Statement]  # newest first
    as_of: datetime


class CardFee(BaseModel):
    fee_id: str
    type: str
    description: str
    statement_id: str
    amount: float
    gst: float
    charged_on: date
    related_due_date: date
    waived_on: date | None


class CardFees(BaseModel):
    card_id: str
    business_date: date
    since: date
    fees: list[CardFee]
    as_of: datetime


class CardsAdapter:
    def __init__(self, gateway: Gateway):
        self._gw = gateway

    async def primary_card(self, ctx: CallContext) -> Card:
        fetched = await self._gw.get_json(SYSTEM, "/cards", ctx)
        cards = fetched.data["cards"]
        if not cards:
            raise NotFound(SYSTEM, "no card for this customer")
        return Card.model_validate(cards[0])

    async def statements(self, ctx: CallContext, card_id: str, count: int = 2) -> Statements:
        fetched = await self._gw.get_json(SYSTEM, f"/cards/{card_id}/statements?count={count}", ctx)
        return Statements.model_validate(fetched.data)

    async def fees(self, ctx: CallContext, card_id: str, months: int = 12) -> CardFees:
        fetched = await self._gw.get_json(SYSTEM, f"/cards/{card_id}/fees?months={months}", ctx)
        return CardFees.model_validate(fetched.data)
