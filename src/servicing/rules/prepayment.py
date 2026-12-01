"""Part-prepayment rule (clause PP-1): logic in code, values from the Policy system (ADR-0005, ADR-0007)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from servicing.gateway.adapters.loans import Loan
from servicing.gateway.adapters.policy import Clause


class PrepaymentParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    charge_pct_individual_floating: float
    charge_pct_other: float
    min_amount: float


@dataclass(frozen=True)
class PrepaymentTerms:
    allowed: bool
    charge: float
    charge_pct: float
    min_amount: float
    clause_id: str
    reason: str | None = None


def individual_floating(loan: Loan) -> bool:
    """Individual borrowers on floating-rate loans: the group exempt from prepayment and
    foreclosure charges in clauses PP-1 and FC-1."""
    return loan.rate_type == "floating" and loan.borrower_type == "individual"


def part_prepayment_terms(clause: Clause, loan: Loan, amount: float) -> PrepaymentTerms:
    p = PrepaymentParams.model_validate(clause.params)
    min_amount = p.min_amount
    pct = p.charge_pct_individual_floating if individual_floating(loan) else p.charge_pct_other
    if amount < min_amount:
        return PrepaymentTerms(False, 0.0, pct, min_amount, clause.clause_id, "below the minimum part-prepayment")
    return PrepaymentTerms(True, round(amount * pct / 100, 2), pct, min_amount, clause.clause_id)
