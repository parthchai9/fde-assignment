"""Payment tools (J2): failed EMI payments, their charges judged against policy, and disputes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from servicing.finance import format_date, format_inr
from servicing.gateway.adapters.payments import Payment
from servicing.gateway.adapters.serviceops import ServiceRequest
from servicing.gateway.core import BackendError
from servicing.rules.charges import ChargeReview, review_bounce_charge
from servicing.tools.actions import ACTIONS
from servicing.tools.base import Card, Proposal, ToolDeps, ToolResult, ToolSpec, ToolStatus
from servicing.tools.common import clause_notes, clause_or_none, clause_source, clause_status, source
from servicing.tools.loans import NoArgs

VERDICT_TEXT = {
    "applies": "Charge applies",
    "reversible": "Can be reversed",
    "not_reversible": "Too late to reverse",
    "no_charge": "No charge",
}


class DisputeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_id: str = Field(description="payment_id of a failed payment from get_failed_payments")


def _failed_view(p: Payment, review: ChargeReview | None) -> dict:
    return {
        "payment_id": p.payment_id,
        "due_date": p.due_date.isoformat(),
        "amount": p.amount,
        "reason": p.failure_text,
        "charge": p.bounce_charge,
        "charge_status": p.charge_status,
        "recovered_on": p.recovered_on.isoformat() if p.recovered_on else None,
        "verdict": review.verdict if review else None,
        "verdict_reason": review.reason if review else None,
    }


async def get_failed_payments(_: NoArgs, deps: ToolDeps) -> ToolResult:
    loan = await deps.loans.primary_loan(deps.ctx)
    history, (clause, gap) = await asyncio.gather(
        deps.payments.history(deps.ctx, loan.loan_id), clause_or_none(deps, "BC-1")
    )
    failed = [
        _failed_view(p, review_bounce_charge(clause, p, history.business_date) if clause else None)
        for p in history.failed
    ]
    return ToolResult(
        status=clause_status(clause) if failed else ToolStatus.OK,
        data={
            "loan_id": loan.loan_id,
            "since": history.since.isoformat(),
            "payments_checked": len(history.payments),
            "failed": failed,
            "clause_id": clause.clause_id if clause else None,
        },
        sources=[source("payments", f"{loan.loan_id} payments since {history.since}", history.as_of)]
        + ([clause_source(clause)] if clause and failed else []),
        notes=clause_notes((clause, gap)) if failed else [],
        card=Card(
            kind="table",
            title=f"Failed EMI payments since {format_date(history.since)}",
            columns=["Due", "EMI", "Reason", "Charge", "Review"],
            rows=[
                [
                    f["due_date"],
                    format_inr(f["amount"]),
                    f["reason"] or "",
                    format_inr(f["charge"]),
                    VERDICT_TEXT[f["verdict"]] if f["verdict"] else "Not checked",
                ]
                for f in failed
            ]
            or [["No failed payments", "", "", "", ""]],
        ),
    )


async def propose_payment_dispute(args: DisputeArgs, deps: ToolDeps) -> ToolResult:
    """Prepare a dispute of a bounce charge for the customer to approve. Nothing is submitted here."""
    loan = await deps.loans.primary_loan(deps.ctx)

    async def existing() -> list[ServiceRequest] | None:
        try:
            return await deps.serviceops.requests(deps.ctx)
        except BackendError:
            return None  # can't check for a duplicate; Service Operations refuses one anyway

    history, (clause, gap), requests = await asyncio.gather(
        deps.payments.history(deps.ctx, loan.loan_id), clause_or_none(deps, "BC-1"), existing()
    )
    if clause is None:
        return ToolResult(status=ToolStatus.UNAVAILABLE, error="can't check the charge against policy", notes=[gap])
    payment = next((p for p in history.failed if p.payment_id == args.payment_id), None)
    review = review_bounce_charge(clause, payment, history.business_date) if payment else None
    duplicate = next(
        (
            r
            for r in requests or []
            if r.type == "payment_dispute" and r.params.get("payment_id") == args.payment_id and r.status == "open"
        ),
        None,
    )

    refusal = None
    if payment is None or review is None:
        refusal = f"there's no failed payment {args.payment_id} in the last 6 months"
    elif duplicate is not None:
        refusal = f"dispute {duplicate.request_id} is already open for that payment"
    elif review.verdict != "reversible":
        refusal = f"the charge can't be reversed: {review.reason} (clause {review.clause_id})"
    sources = [source("payments", args.payment_id, history.as_of), clause_source(clause)]
    if refusal or payment is None or review is None:
        return ToolResult(
            status=clause_status(clause),
            data={"allowed": False, "payment_id": args.payment_id, "reason": refusal},
            sources=sources,
            notes=clause_notes((clause, gap)),
        )

    spec = ACTIONS["payment_dispute"]
    due = payment.due_date.isoformat()
    proposal = Proposal(
        action=spec.name,
        loan_id=loan.loan_id,
        params={
            "payment_id": payment.payment_id,
            "due_date": due,
            "charge": payment.bounce_charge,
            "reason": payment.failure_reason,
            "clause_id": review.clause_id,
        },
        title="Dispute a bounce charge",
        rows=[
            ["Request", "Reverse bounce charge"],
            ["Payment", f"EMI due {format_date(due)}"],
            ["Charge", format_inr(payment.bounce_charge)],
            ["Grounds", f"{payment.failure_text} ({review.clause_id})"],
        ],
        # Spoken as well as shown; worded without "yes", "no" or "go ahead" (see the echo guard).
        prompt=(
            f"I'll raise a dispute to reverse the {format_inr(payment.bounce_charge)} bounce charge on your EMI due "
            f"{format_date(due)}, because the debit failed through an error at our end. Shall I submit it?"
        ),
        requires_otp=spec.requires_otp,
    )
    return ToolResult(
        status=clause_status(clause),
        data={"allowed": True, "payment_id": payment.payment_id, "charge": payment.bounce_charge},
        sources=sources,
        notes=clause_notes((clause, gap)),
        card=Card(kind="confirm", title=proposal.title, rows=proposal.rows),
        proposal=proposal,
    )


async def get_service_requests(_: NoArgs, deps: ToolDeps) -> ToolResult:
    requests = await deps.serviceops.requests(deps.ctx)
    labels = {"payment_dispute": "Charge dispute", "part_prepayment": "Part-prepayment"}
    rows = []
    for r in requests:
        next_step = (
            f"Reply by {format_date(r.details['respond_by'])}"
            if "respond_by" in r.details
            else f"Debit on {format_date(r.details['debit_on'])}"
            if "debit_on" in r.details
            else ""
        )
        rows.append([r.request_id, labels.get(r.type, r.type), r.status, next_step])
    return ToolResult(
        status=ToolStatus.OK,
        data={"requests": [r.model_dump(mode="json") for r in requests]},
        sources=[source("serviceops", "customer requests", datetime.now(UTC).isoformat(timespec="seconds"))],
        card=Card(kind="table", title="Your service requests", columns=["Request", "Type", "Status", "Next"], rows=rows)
        if rows
        else None,
    )


PAYMENT_TOOLS = [
    ToolSpec(
        "get_failed_payments",
        "Failed EMI payments in the last 6 months, with each bounce charge judged against policy "
        "(applies, or can be reversed).",
        NoArgs,
        get_failed_payments,
        filler="Let me pull up your recent payments.",
    ),
    ToolSpec(
        "propose_payment_dispute",
        "Prepare a dispute to reverse a bounce charge, for the customer to confirm. Use only when the customer "
        "asks to dispute or reverse a charge. It does not submit anything.",
        DisputeArgs,
        propose_payment_dispute,
    ),
    ToolSpec(
        "get_service_requests",
        "The customer's service requests (disputes, prepayment requests) and their status.",
        NoArgs,
        get_service_requests,
    ),
]
