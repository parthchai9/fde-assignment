"""Foreclosure terms (clause FC-1): lock-in, charge and amount. Logic in code, values from policy."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from servicing.gateway.adapters.loans import ForeclosureQuote, Loan
from servicing.gateway.adapters.policy import Clause
from servicing.rules.prepayment import individual_floating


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


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def foreclosure_terms(
    clause: Clause, loan: Loan, quote: ForeclosureQuote, unpaid_charges: float | None
) -> ForeclosureTerms:
    p = clause.params
    eligible_from = add_months(loan.disbursed_on, int(p["lock_in_months"]))
    pct = float(p["charge_pct_individual_floating"] if individual_floating(loan) else p["charge_pct_other"])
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
