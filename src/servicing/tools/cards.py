"""Card tools (cards workflow): why a bill changed, fees and whether they can be waived, and a
fee-reversal request. Reuses Payments and Service Operations; adds only the Cards system."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, ConfigDict, Field

from servicing.finance import format_date, format_inr
from servicing.gateway.adapters.cards import CardFee
from servicing.gateway.adapters.payments import PaymentHistory
from servicing.gateway.adapters.serviceops import ServiceRequest
from servicing.gateway.core import BackendError
from servicing.rules.waiver import FeeWaiverParams, WaiverReview, review_fee_waiver
from servicing.statements import compare_statements
from servicing.tools.base import Card, NoArgs, Proposal, ToolDeps, ToolResult, ToolSpec, ToolStatus
from servicing.tools.common import clause_notes, clause_or_none, clause_source, clause_status, code_step, source

CATEGORY_LABELS = {"purchases": "Purchases", "fees": "Fees", "interest": "Finance charges", "taxes": "GST"}
REVIEW_TEXT = {
    "waivable": "Can be waived",
    "already_waived": "Already reversed",
    "not_covered": "Not covered",
    "too_late": "Paid too late to waive",
    "used_this_period": "Waiver already used",
    "unknown": "Not checked",
}


class FeeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fee_id: str = Field(description="fee_id of a fee from get_card_fees")


def _signed_inr(amount: float) -> str:
    sign = "+" if amount > 0 else "−" if amount < 0 else ""
    return f"{sign}{format_inr(abs(amount))}"


async def _payments(deps: ToolDeps, card_id: str, months: int) -> tuple[PaymentHistory | None, str | None]:
    try:
        return await deps.payments.history(deps.ctx, card_id, months), None
    except BackendError as exc:
        return None, f"Payments system unavailable ({exc.reason}); payment dates not checked."


async def _reversals(deps: ToolDeps) -> dict[str, ServiceRequest] | None:
    """Fee reversals already requested, by fee. None if Service Operations can't be checked."""
    try:
        requests = await deps.serviceops.requests(deps.ctx)
    except BackendError:
        return None
    return {r.params["fee_id"]: r for r in requests if r.type == "fee_reversal" and "fee_id" in r.params}


def _days_late(history: PaymentHistory | None, due) -> int | None:
    if history is None:
        return None
    paid = next((p.paid_on for p in history.payments if p.due_date == due and p.paid_on), None)
    return (paid - due).days if paid else None


async def explain_card_bill(_: NoArgs, deps: ToolDeps) -> ToolResult:
    card = await deps.cards.primary_card(deps.ctx)
    statements, (history, gap) = await asyncio.gather(
        deps.cards.statements(deps.ctx, card.card_id, 2), _payments(deps, card.card_id, 3)
    )
    if len(statements.statements) < 2:
        return ToolResult(status=ToolStatus.UNAVAILABLE, error="there's no earlier statement to compare with")
    current, previous = statements.statements
    comparison = compare_statements(previous, current)

    late = None
    days = _days_late(history, previous.due_date)
    if days is not None and days > 0:
        paid = next(p for p in history.payments if p.due_date == previous.due_date)
        late = {"due_date": previous.due_date.isoformat(), "paid_on": paid.paid_on.isoformat(), "days_late": days}

    rows = [
        [CATEGORY_LABELS[c.category], format_inr(c.previous), format_inr(c.current), _signed_inr(c.change)]
        for c in comparison.categories
        if c.previous or c.current
    ]
    rows.append(
        [
            "Total due",
            format_inr(comparison.previous_total),
            format_inr(comparison.current_total),
            _signed_inr(comparison.change),
        ]
    )
    if late:
        rows.append(
            [
                "Previous bill paid",
                f"due {format_date(late['due_date'])}",
                f"paid {format_date(late['paid_on'])}",
                f"{days} days late",
            ]
        )
    sources = [
        source("cards", f"{current.statement_id}, {previous.statement_id}", statements.as_of),
        source("calculator", "statement lines summed by category", statements.as_of),
    ]
    if history is not None:
        sources.append(source("payments", f"{card.card_id} payments", history.as_of))
    return ToolResult(
        status=ToolStatus.OK if history is not None else ToolStatus.DEGRADED,
        data={
            "card_last4": card.last4,
            "current": {
                "statement_date": current.statement_date.isoformat(),
                "due_date": current.due_date.isoformat(),
                "total": current.total_due,
            },
            "previous": {"statement_date": previous.statement_date.isoformat(), "total": previous.total_due},
            "change": comparison.change,
            "categories": [
                {"category": c.category, "previous": c.previous, "current": c.current, "change": c.change}
                for c in comparison.categories
            ],
            "new_charges": [
                {"category": line.category, "description": line.description, "amount": line.amount}
                for line in current.lines
                if line.category != "purchases"
            ],
            "previous_bill_late": late,
        },
        sources=sources,
        notes=[gap] if gap else [],
        card=Card(
            kind="table",
            title=f"Bill of {format_date(current.statement_date)} vs previous",
            columns=["", format_date(previous.statement_date), format_date(current.statement_date), "Change"],
            rows=rows,
        ),
    )


def _review(
    clause, fee: CardFee, history, fees: list[CardFee], business_date, reversals
) -> tuple[WaiverReview, ServiceRequest | None]:
    requested = (reversals or {}).get(fee.fee_id)
    past = [f.waived_on for f in fees if f.waived_on] + [
        r.created_on for r in (reversals or {}).values() if r.status in ("open", "approved")
    ]
    return review_fee_waiver(clause, fee, _days_late(history, fee.related_due_date), past, business_date), requested


async def get_card_fees(_: NoArgs, deps: ToolDeps) -> ToolResult:
    card = await deps.cards.primary_card(deps.ctx)
    fees, (clause, gap), (history, pay_gap), reversals = await asyncio.gather(
        deps.cards.fees(deps.ctx, card.card_id),
        clause_or_none(deps, "fee_waiver"),
        _payments(deps, card.card_id, 12),
        _reversals(deps),
    )
    items = []
    for fee in fees.fees:
        review, requested = (
            _review(clause, fee, history, fees.fees, fees.business_date, reversals)
            if clause
            else (
                None,
                None,
            )
        )
        items.append(
            {
                "fee_id": fee.fee_id,
                "description": fee.description,
                "statement_id": fee.statement_id,
                "charged_on": fee.charged_on.isoformat(),
                "amount": fee.amount,
                "gst": fee.gst,
                "total": round(fee.amount + fee.gst, 2),
                "verdict": review.verdict if review else None,
                "verdict_reason": review.reason if review else None,
                "eligible_again": review.eligible_again.isoformat() if review and review.eligible_again else None,
                "reversal_requested": requested.request_id if requested else None,
            }
        )
    params = FeeWaiverParams.model_validate(clause.params) if clause else None

    def review_cell(item: dict) -> str:
        if item["reversal_requested"]:
            return f"Reversal requested ({item['reversal_requested']})"
        return REVIEW_TEXT[item["verdict"]] if item["verdict"] else "Not checked"

    sources = [source("cards", f"{card.card_id} fees since {fees.since}", fees.as_of)]
    if clause:
        sources.append(clause_source(clause))
    if history is not None:
        sources.append(source("payments", f"{card.card_id} payments", history.as_of))
    notes = clause_notes((clause, gap)) + ([pay_gap] if pay_gap else [])
    return ToolResult(
        status=clause_status(clause) if history is not None else ToolStatus.DEGRADED,
        data={
            "card_last4": card.last4,
            "since": fees.since.isoformat(),
            "fees": items,
            "clause_id": clause.clause_id if clause else None,
            "waiver_rule": params.model_dump() if params else None,
        },
        sources=sources,
        notes=notes,
        card=Card(
            kind="table",
            title=f"Card fees since {format_date(fees.since)}",
            columns=["Charged", "Fee", "Amount", "GST", "Review"],
            rows=[
                [
                    format_date(i["charged_on"]),
                    i["description"],
                    format_inr(i["amount"]),
                    format_inr(i["gst"]),
                    review_cell(i),
                ]
                for i in items
            ]
            or [["No fees", "", "", "", ""]],
        ),
    )


async def propose_fee_reversal(args: FeeArgs, deps: ToolDeps) -> ToolResult:
    """Prepare a fee reversal for the customer to approve. Nothing is submitted here."""
    card = await deps.cards.primary_card(deps.ctx)
    fees, (clause, gap), (history, pay_gap), reversals = await asyncio.gather(
        deps.cards.fees(deps.ctx, card.card_id),
        clause_or_none(deps, "fee_waiver"),
        _payments(deps, card.card_id, 12),
        _reversals(deps),
    )
    if clause is None:
        return ToolResult(status=ToolStatus.UNAVAILABLE, error="can't check the fee against policy", notes=[gap])
    fee = next((f for f in fees.fees if f.fee_id == args.fee_id), None)
    review, requested = _review(clause, fee, history, fees.fees, fees.business_date, reversals) if fee else (None, None)

    refusal = None
    if fee is None or review is None:
        refusal = f"there's no fee {args.fee_id} on your card in the last 12 months"
    elif requested is not None:
        refusal = f"reversal {requested.request_id} was already requested for that fee"
    elif review.verdict != "waivable":
        refusal = f"the fee can't be waived: {review.reason} (clause {review.clause_id})"
    sources = [source("cards", args.fee_id, fees.as_of), clause_source(clause)]
    notes = clause_notes((clause, gap)) + ([pay_gap] if pay_gap else [])
    if refusal or fee is None or review is None:
        return ToolResult(
            status=clause_status(clause),
            data={
                "allowed": False,
                "fee_id": args.fee_id,
                "reason": refusal,
                # When a waiver is possible again; not for a fee whose reversal is already requested.
                "eligible_again": (
                    review.eligible_again.isoformat()
                    if review and review.eligible_again and requested is None
                    else None
                ),
            },
            sources=sources,
            notes=notes,
        )

    total = round(fee.amount + fee.gst, 2)
    period = FeeWaiverParams.model_validate(clause.params).period_months
    code = await code_step(deps, "fee_reversal")
    proposal = Proposal(
        action="fee_reversal",
        account_id=card.card_id,
        params={
            "fee_id": fee.fee_id,
            "statement_id": fee.statement_id,
            "fee": fee.amount,
            "gst": fee.gst,
            "total": total,
            "card_last4": card.last4,
            "clause_id": review.clause_id,
        },
        title="Reverse a late payment fee",
        rows=[
            ["Card", f"Ending {card.last4}"],
            ["Fee", f"{fee.description}, charged {format_date(fee.charged_on)}"],
            ["Reversal", f"{format_inr(fee.amount)} + {format_inr(fee.gst)} GST = {format_inr(total)}"],
            ["Grounds", f"Goodwill waiver, once in {period} months ({review.clause_id})"],
            *code.rows,
        ],
        # Spoken as well as shown; worded without "yes", "no" or "go ahead" (see the echo guard).
        prompt=(
            f"I'll request a reversal of the {format_inr(fee.amount)} late payment fee and the {format_inr(fee.gst)} "
            f"GST on it, {format_inr(total)} in all, on your card ending {card.last4}. This uses your one goodwill "
            f"waiver for {period} months. Shall I submit it?{code.prompt}"
        ),
        requires_otp=code.required,
        otp_to=code.mobile_last4,
    )
    return ToolResult(
        status=clause_status(clause),
        data={"allowed": True, "fee_id": fee.fee_id, "total": total},
        sources=sources,
        notes=notes,
        card=Card(kind="confirm", title=proposal.title, rows=proposal.rows),
        proposal=proposal,
    )


CARD_TOOLS = [
    ToolSpec(
        "explain_card_bill",
        "Why the latest card bill differs from the previous one: totals by category (purchases, fees, finance "
        "charges, GST), the new charges, and whether the previous bill was paid late.",
        NoArgs,
        explain_card_bill,
    ),
    ToolSpec(
        "get_card_fees",
        "Fees charged on the card in the last 12 months, each judged against the fee-waiver policy.",
        NoArgs,
        get_card_fees,
        rules=("fee_waiver",),
    ),
    ToolSpec(
        "propose_fee_reversal",
        "Prepare a request to reverse a card fee, for the customer to confirm. Use only when the customer asks to "
        "waive or reverse a fee. It does not submit anything.",
        FeeArgs,
        propose_fee_reversal,
        rules=("fee_waiver",),
        actions=("fee_reversal",),
    ),
]
