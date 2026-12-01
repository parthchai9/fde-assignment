"""Policy rules for J2 (bounce charges, BC-1) and J3 (foreclosure, FC-1): logic in code, values from clauses."""

from datetime import UTC, date, datetime

from servicing.finance import add_months
from servicing.gateway.adapters.loans import ForeclosureQuote, Loan
from servicing.gateway.adapters.payments import Payment
from servicing.gateway.adapters.policy import Clause
from servicing.rules.charges import review_bounce_charge
from servicing.rules.foreclosure import foreclosure_terms

NOW = datetime(2026, 12, 1, tzinfo=UTC)
BC1 = Clause(
    clause_id="BC-1",
    title="Bounce charges",
    text="...",
    params={"charge": 590, "customer_reasons": ["insufficient_funds"], "reversal_window_days": 180},
    effective_from=date(2024, 4, 1),
    version="1",
    synthetic=True,
    fetched_at=NOW,
)
FC1 = BC1.model_copy(
    update={
        "clause_id": "FC-1",
        "params": {"lock_in_months": 12, "charge_pct_individual_floating": 0.0, "charge_pct_other": 4.0},
    }
)


def failed(reason: str, due: date, charge: float = 590) -> Payment:
    return Payment(
        payment_id="P1",
        account_id="L1",
        due_date=due,
        amount=24_471,
        paid_on=None,
        status="failed",
        failure_reason=reason,
        failure_text=reason,
        bounce_charge=charge,
        charge_status="outstanding",
        recovered_on=None,
    )


def test_customer_side_failure_keeps_the_charge():
    review = review_bounce_charge(BC1, failed("insufficient_funds", date(2026, 9, 5)), date(2026, 12, 1))
    assert review.verdict == "applies"


def test_lender_side_failure_is_reversible_within_the_window():
    review = review_bounce_charge(BC1, failed("lender_technical_error", date(2026, 9, 5)), date(2026, 12, 1))
    assert (review.verdict, review.charge, review.clause_id) == ("reversible", 590, "BC-1")


def test_lender_side_failure_outside_the_window_is_not_reversible():
    review = review_bounce_charge(BC1, failed("lender_technical_error", date(2026, 5, 5)), date(2026, 12, 1))
    assert review.verdict == "not_reversible" and "180 days" in review.reason


def test_no_charge_nothing_to_review():
    assert (
        review_bounce_charge(BC1, failed("lender_technical_error", date(2026, 9, 5), 0), date(2026, 12, 1)).verdict
        == "no_charge"
    )


def loan(disbursed: date, rate_type="floating", borrower="individual") -> Loan:
    return Loan(
        loan_id="L1",
        product="Home loan",
        rate_type=rate_type,
        borrower_type=borrower,
        outstanding_principal=1_000_000,
        annual_rate_pct=9.0,
        remaining_months=120,
        current_emi=12_668,
        disbursed_on=disbursed,
        next_emi_date=date(2026, 12, 5),
        as_of=NOW,
    )


QUOTE = ForeclosureQuote(
    loan_id="L1",
    quote_date=date(2026, 12, 1),
    valid_until=date(2026, 12, 4),
    principal_outstanding=1_000_000,
    interest_accrued=6_411.0,
    interest_days=26,
    as_of=NOW,
)


def test_foreclosure_after_lock_in_with_no_charge_for_individual_floating():
    t = foreclosure_terms(FC1, loan(date(2025, 6, 1)), QUOTE, unpaid_charges=590)
    assert t.allowed and t.eligible_from == date(2026, 6, 1)
    assert (t.charge, t.total) == (0, 1_000_000 + 6_411 + 590)


def test_foreclosure_inside_lock_in_is_refused():
    t = foreclosure_terms(FC1, loan(date(2026, 8, 1)), QUOTE, unpaid_charges=0)
    assert not t.allowed and t.eligible_from == date(2027, 8, 1)


def test_foreclosure_charge_for_fixed_rate():
    t = foreclosure_terms(FC1, loan(date(2025, 1, 1), rate_type="fixed"), QUOTE, unpaid_charges=0)
    assert (t.charge_pct, t.charge, t.total) == (4.0, 40_000, 1_000_000 + 6_411 + 40_000)


def test_unknown_unpaid_charges_means_no_total_rather_than_a_low_one():
    t = foreclosure_terms(FC1, loan(date(2025, 6, 1)), QUOTE, unpaid_charges=None)
    assert t.allowed and t.total is None


def test_add_months_clamps_to_month_end():
    assert add_months(date(2025, 1, 31), 1) == date(2025, 2, 28)
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2025, 11, 15), 3) == date(2026, 2, 15)
    assert add_months(date(2026, 12, 1), -12) == date(2025, 12, 1)
