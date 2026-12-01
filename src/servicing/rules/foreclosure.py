"""Foreclosure terms (clause FC-1): lock-in, charge and amount. Logic in code, values from policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from servicing.finance import add_months
from servicing.gateway.adapters.loans import ForeclosureQuote, Loan
from servicing.gateway.adapters.policy import Clause
from servicing.rules.prepayment import individual_floating


class ForeclosureParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lock_in_months: int = Field(ge=0)
    charge_pct_individual_floating: float
    charge_pct_other: float


@dataclass(frozen=True)
class ForeclosureTerms:
    allowed: bool
    eligible_from: date
    charge_pct: float
    charge: float
    principal: float
    interest: float
    unpaid_charges: float | None  # None: the Payments system couldn't be checked
    total: float | None  # None when any part of it is unknown: never a silently low figure
    clause_id: str


def foreclosure_terms(
    clause: Clause, loan: Loan, quote: ForeclosureQuote, unpaid_charges: float | None
) -> ForeclosureTerms:
    p = ForeclosureParams.model_validate(clause.params)
    eligible_from = add_months(loan.disbursed_on, p.lock_in_months)
    pct = p.charge_pct_individual_floating if individual_floating(loan) else p.charge_pct_other
    charge = round(quote.principal_outstanding * pct / 100, 2)
    total = None
    if unpaid_charges is not None:
        total = round(quote.principal_outstanding + quote.interest_accrued + unpaid_charges + charge, 2)
    return ForeclosureTerms(
        allowed=quote.quote_date >= eligible_from,
        eligible_from=eligible_from,
        charge_pct=pct,
        charge=charge,
        principal=quote.principal_outstanding,
        interest=quote.interest_accrued,
        unpaid_charges=unpaid_charges,
        total=total,
        clause_id=clause.clause_id,
    )
