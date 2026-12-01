"""Part-prepayment rule (clause PP-1): logic in code, values from the Policy system (ADR-0005, ADR-0007)."""

from __future__ import annotations

from dataclasses import dataclass

from servicing.gateway.adapters.loans import Loan
from servicing.gateway.adapters.policy import Clause


@dataclass(frozen=True)
class PrepaymentTerms:
    allowed: bool
    charge: float
    charge_pct: float
    min_amount: float
    clause_id: str
    reason: str | None = None


def part_prepayment_terms(clause: Clause, loan: Loan, amount: float) -> PrepaymentTerms:
    p = clause.params
    min_amount = float(p["min_amount"])
    exempt = loan.rate_type == "floating" and loan.borrower_type == "individual"
    pct = float(p["charge_pct_individual_floating"] if exempt else p["charge_pct_other"])
    if amount < min_amount:
        return PrepaymentTerms(False, 0.0, pct, min_amount, clause.clause_id, "below the minimum part-prepayment")
    return PrepaymentTerms(True, round(amount * pct / 100, 2), pct, min_amount, clause.clause_id)
