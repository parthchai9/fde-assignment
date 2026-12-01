"""Fee-waiver rule (LF-1) and the bill comparison calculator: pure functions, synthetic values."""

from datetime import UTC, date, datetime

import pytest

from servicing.gateway.adapters.cards import CardFee, Statement, StatementLine
from servicing.gateway.adapters.policy import Clause
from servicing.rules.waiver import review_fee_waiver
from servicing.statements import compare_statements

TODAY = date(2026, 12, 1)
LF1 = Clause(
    clause_id="LF-1",
    title="t",
    text="t",
    params={"fee_types": ["late_payment_fee"], "period_months": 12, "max_days_late": 7},
    effective_from=date(2025, 1, 1),
    version="1",
    synthetic=True,
    fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
)


def fee(type_="late_payment_fee", waived_on=None) -> CardFee:
    return CardFee(
        fee_id="F1",
        type=type_,
        description="Late payment fee",
        statement_id="S1",
        amount=750,
        gst=135,
        charged_on=date(2026, 11, 15),
        related_due_date=date(2026, 11, 4),
        waived_on=waived_on,
    )


def test_first_waiver_within_the_grace_period_is_allowed():
    assert review_fee_waiver(LF1, fee(), 2, [], TODAY).verdict == "waivable"


def test_one_waiver_per_period():
    review = review_fee_waiver(LF1, fee(), 2, [date(2026, 6, 20)], TODAY)
    assert review.verdict == "used_this_period" and review.eligible_again == date(2027, 6, 20)
    # A waiver more than 12 months ago doesn't count.
    assert review_fee_waiver(LF1, fee(), 2, [date(2025, 11, 30)], TODAY).verdict == "waivable"


@pytest.mark.parametrize(
    ("f", "days_late", "verdict"),
    [
        (fee(), 8, "too_late"),
        (fee(), 7, "waivable"),
        (fee(), None, "unknown"),
        (fee(type_="annual_fee"), 1, "not_covered"),
        (fee(waived_on=date(2026, 11, 20)), 1, "already_waived"),
    ],
)
def test_waiver_verdicts(f, days_late, verdict):
    assert review_fee_waiver(LF1, f, days_late, [], TODAY).verdict == verdict


def statement(*lines: tuple[str, float]) -> Statement:
    items = [StatementLine(date=TODAY, description="x", category=c, amount=a) for c, a in lines]
    return Statement(
        statement_id="S",
        period_from=TODAY,
        period_to=TODAY,
        statement_date=TODAY,
        due_date=TODAY,
        lines=items,
        total_due=round(sum(a for _, a in lines), 2),
    )


def test_bill_comparison_by_category():
    before = statement(("purchases", 21_684.0))
    after = statement(("purchases", 28_627.0), ("fees", 750.0), ("interest", 873.30), ("taxes", 292.19))
    c = compare_statements(before, after)
    assert c.change == 8_858.49
    assert {x.category: x.change for x in c.categories} == {
        "purchases": 6_943.0,
        "fees": 750.0,
        "interest": 873.30,
        "taxes": 292.19,
    }


def test_a_statement_whose_lines_dont_add_up_is_refused():
    bad = statement(("purchases", 100.0)).model_copy(update={"total_due": 120.0})
    with pytest.raises(ValueError, match="add up"):
        compare_statements(bad, bad)
