"""Bounce-charge review (clause BC-1): was a charge on a failed EMI correct, and can it be reversed?"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing.gateway.adapters.payments import Payment
from servicing.gateway.adapters.policy import Clause

Verdict = Literal["applies", "reversible", "not_reversible", "no_charge"]


class BounceChargeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    charge: float
    customer_reasons: list[str]  # failure reasons on the customer's side: the charge applies
    reversal_window_days: int = Field(gt=0)


@dataclass(frozen=True)
class ChargeReview:
    verdict: Verdict
    charge: float
    clause_id: str
    reason: str


def review_bounce_charge(clause: Clause, payment: Payment, business_date: date) -> ChargeReview:
    """Judge one failed payment's charge. business_date is the payments system's, not the server clock."""
    p = BounceChargeParams.model_validate(clause.params)
    if payment.bounce_charge == 0:
        return ChargeReview("no_charge", 0.0, clause.clause_id, "no bounce charge was applied")
    if payment.failure_reason in p.customer_reasons:
        return ChargeReview(
            "applies", payment.bounce_charge, clause.clause_id, "the failure was on the customer's side"
        )
    age_days = (business_date - payment.due_date).days
    if age_days > p.reversal_window_days:
        return ChargeReview(
            "not_reversible",
            payment.bounce_charge,
            clause.clause_id,
            f"reversal must be requested within {p.reversal_window_days} days of the failed debit",
        )
    return ChargeReview(
        "reversible", payment.bounce_charge, clause.clause_id, "the failure was caused by an error at the lender"
    )
