"""Fee waiver once per period (cards clause LF-1): may a fee be reversed as a goodwill waiver?

Logic in code, values (which fees, the period, how late a payment may be) from the clause.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing.finance import add_months, format_date
from servicing.gateway.adapters.cards import CardFee
from servicing.gateway.adapters.policy import Clause

WaiverVerdict = Literal["waivable", "already_waived", "not_covered", "too_late", "used_this_period", "unknown"]


class FeeWaiverParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fee_types: list[str] = Field(min_length=1)  # fees the waiver covers
    period_months: int = Field(gt=0)  # at most one waiver in any period of this length
    max_days_late: int = Field(ge=0)  # the late payment must have arrived within this many days


@dataclass(frozen=True)
class WaiverReview:
    verdict: WaiverVerdict
    clause_id: str
    reason: str
    eligible_again: date | None = None  # when the period since the last waiver ends


def review_fee_waiver(
    clause: Clause, fee: CardFee, days_late: int | None, past_waivers: list[date], business_date: date
) -> WaiverReview:
    """days_late: how late the payment behind the fee arrived, or None if Payments couldn't say.
    past_waivers: dates of earlier waivers on the card. business_date is the cards system's."""
    p = FeeWaiverParams.model_validate(clause.params)
    cid = clause.clause_id
    if fee.waived_on is not None:
        return WaiverReview("already_waived", cid, f"this fee was already reversed on {format_date(fee.waived_on)}")
    if fee.type not in p.fee_types:
        return WaiverReview("not_covered", cid, "only late payment fees can be waived")
    window_start = add_months(business_date, -p.period_months)
    recent = sorted(d for d in past_waivers if d > window_start)
    if recent:
        again = add_months(recent[-1], p.period_months)
        return WaiverReview(
            "used_this_period",
            cid,
            f"a fee was already waived on {format_date(recent[-1])}, and one waiver is allowed in any "
            f"{p.period_months} months",
            eligible_again=again,
        )
    if days_late is None:
        return WaiverReview("unknown", cid, "couldn't check when the payment arrived")
    if days_late > p.max_days_late:
        return WaiverReview(
            "too_late", cid, f"the payment arrived {days_late} days late; the limit is {p.max_days_late} days"
        )
    return WaiverReview(
        "waivable",
        cid,
        f"the payment arrived {days_late} days late, within {p.max_days_late} days, and no fee was waived in the "
        f"last {p.period_months} months",
    )
