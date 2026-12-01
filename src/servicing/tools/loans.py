"""Loan-servicing tools (J1, J3). Figures come from finance.py and policy values from the Policy system.

Independent backend calls run in parallel. If the Policy system fails, the answer still
carries the loan figures and says what couldn't be confirmed (partial answer, ADR-0006).
"""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing import finance
from servicing.finance import format_date, format_inr
from servicing.gateway.adapters.payments import OutstandingCharges
from servicing.gateway.core import BackendError
from servicing.rules.foreclosure import foreclosure_terms
from servicing.rules.prepayment import PrepaymentParams, part_prepayment_terms
from servicing.tools.base import Card, NoArgs, Proposal, Source, ToolDeps, ToolResult, ToolSpec, ToolStatus
from servicing.tools.common import clause_notes, clause_or_none, clause_source, clause_status, source


class PrepaymentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float = Field(gt=0, description="Prepayment amount in rupees")
    mode: Literal["reduce_tenure", "reduce_emi"] = Field(
        "reduce_tenure", description="Keep the EMI and shorten the loan, or keep the tenure and lower the EMI"
    )


MODE_LABELS = {"reduce_tenure": "Keep EMI, shorten loan", "reduce_emi": "Keep tenure, lower EMI"}


def _loan_source(loan_id: str, as_of: object) -> Source:
    return source("loans", loan_id, as_of)


async def get_loan_summary(_: NoArgs, deps: ToolDeps) -> ToolResult:
    loan = await deps.loans.primary_loan(deps.ctx)
    return ToolResult(
        status=ToolStatus.OK,
        data=loan.model_dump(mode="json"),
        sources=[_loan_source(loan.loan_id, loan.as_of)],
        card=Card(
            kind="kv",
            title=f"Loan {loan.loan_id}",
            rows=[
                ["Product", loan.product],
                ["Outstanding", format_inr(loan.outstanding_principal)],
                ["Interest rate", f"{loan.annual_rate_pct:.2f}%"],
                ["EMI", format_inr(loan.current_emi)],
                ["Remaining tenure", f"{loan.remaining_months} months"],
                ["Next EMI", loan.next_emi_date.isoformat()],
            ],
        ),
    )


async def get_rate_history(_: NoArgs, deps: ToolDeps) -> ToolResult:
    loan = await deps.loans.primary_loan(deps.ctx)
    hist, (clause, gap) = await asyncio.gather(
        deps.loans.rate_history(deps.ctx, loan.loan_id), clause_or_none(deps, "rate_reset")
    )
    changes = hist.changes
    latest = changes[-1]
    previous = changes[-2] if len(changes) > 1 else None
    return ToolResult(
        status=clause_status(clause),
        data={
            "loan_id": loan.loan_id,
            "changes": [c.model_dump(mode="json") for c in changes],
            "latest_change": latest.model_dump(mode="json"),
            "previous": previous.model_dump(mode="json") if previous else None,
            "policy": {"clause_id": clause.clause_id, "text": clause.text} if clause else None,
        },
        sources=[_loan_source(loan.loan_id, hist.as_of)] + ([clause_source(clause)] if clause else []),
        notes=clause_notes((clause, gap)),
        card=Card(
            kind="table",
            title="Interest rate history",
            columns=["Effective", "Rate", "EMI", "Reason"],
            rows=[[c.effective.isoformat(), f"{c.annual_rate_pct:.2f}%", format_inr(c.emi), c.reason] for c in changes],
        ),
    )


async def simulate_prepayment(args: PrepaymentArgs, deps: ToolDeps) -> ToolResult:
    loan, (clause, gap) = await asyncio.gather(
        deps.loans.primary_loan(deps.ctx), clause_or_none(deps, "part_prepayment")
    )
    terms = part_prepayment_terms(clause, loan, args.amount) if clause else None
    sources = [_loan_source(loan.loan_id, loan.as_of)] + ([clause_source(clause)] if clause else [])

    if terms is not None and not terms.allowed:
        return ToolResult(
            status=clause_status(clause),
            data={
                "loan_id": loan.loan_id,
                "allowed": False,
                "amount": args.amount,
                "reason": terms.reason,
                "min_amount": terms.min_amount,
                "clause_id": terms.clause_id,
            },
            sources=sources,
            notes=clause_notes((clause, gap)),
        )
    try:
        sim = finance.simulate_prepayment(
            loan.outstanding_principal, loan.annual_rate_pct, loan.remaining_months, args.amount, args.mode
        )
    except ValueError as exc:
        return ToolResult(status=ToolStatus.UNAVAILABLE, error=str(exc))

    charge_row = (
        f"{format_inr(terms.charge)} ({terms.clause_id})" if terms else "Not confirmed: policy system unavailable"
    )
    return ToolResult(
        status=clause_status(clause),
        data={
            "loan_id": loan.loan_id,
            "allowed": True,
            "mode": sim.mode,
            "amount": sim.amount,
            "current_emi": round(sim.current_emi, 2),
            "new_emi": round(sim.new_emi, 2),
            "months_saved": sim.current_months - sim.new_months,
            "interest_saved": round(sim.interest_saved, 2),
            "charge": terms.charge if terms else None,
            "clause_id": terms.clause_id if terms else None,
        },
        sources=[*sources, Source(system="calculator", record="amortisation: EMI = P·r·(1+r)^n / ((1+r)^n − 1)")],
        notes=clause_notes((clause, gap)),
        card=Card(
            kind="kv",
            title="Prepayment simulation (indicative)",
            rows=[
                ["Prepayment", format_inr(sim.amount)],
                ["Option", MODE_LABELS[sim.mode]],
                ["EMI", f"{format_inr(sim.current_emi)} → {format_inr(sim.new_emi)}"],
                ["Tenure", f"{sim.current_months} → {sim.new_months} months"],
                ["Interest saved", format_inr(sim.interest_saved)],
                ["Prepayment charge", charge_row],
            ],
        ),
    )


async def get_prepayment_options(_: NoArgs, deps: ToolDeps) -> ToolResult:
    """J3: part-prepayment and foreclosure, across Loan Management, Policy and Payments."""
    loan = await deps.loans.primary_loan(deps.ctx)

    async def unpaid() -> tuple[OutstandingCharges | None, str | None]:
        try:
            return await deps.payments.outstanding_charges(deps.ctx, loan.loan_id), None
        except BackendError as exc:
            return None, f"Payments system unavailable ({exc.reason}); unpaid charges not checked."

    quote, (pp, pp_gap), (fc, fc_gap), (outstanding, charges_gap) = await asyncio.gather(
        deps.loans.foreclosure_quote(deps.ctx, loan.loan_id),
        clause_or_none(deps, "part_prepayment"),
        clause_or_none(deps, "foreclosure"),
        unpaid(),
    )
    charges = outstanding.total if outstanding else None
    part = part_prepayment_terms(pp, loan, PrepaymentParams.model_validate(pp.params).min_amount) if pp else None
    fore = foreclosure_terms(fc, loan, quote, charges) if fc else None

    rows = [
        [
            "Part-prepayment",
            f"Any amount from {format_inr(part.min_amount)}; charge {part.charge_pct:g}% ({part.clause_id})"
            if part
            else "Not confirmed: policy system unavailable",
        ]
    ]
    if fore:
        when = (
            f"Allowed (lock-in ended {format_date(fore.eligible_from)})"
            if fore.allowed
            else f"Not before {format_date(fore.eligible_from)} (lock-in)"
        )
        rows += [
            ["Foreclosure", f"{when} ({fore.clause_id})"],
            ["Foreclosure charge", f"{format_inr(fore.charge)} ({fore.charge_pct:g}%)"],
        ]
    else:
        rows.append(["Foreclosure", "Not confirmed: policy system unavailable"])
    rows += [
        ["Principal outstanding", format_inr(quote.principal_outstanding)],
        [f"Interest accrued ({quote.interest_days} days)", format_inr(quote.interest_accrued)],
        ["Unpaid charges", format_inr(charges) if charges is not None else "Not confirmed: payments unavailable"],
    ]
    if fore and fore.allowed:
        rows.append(
            [
                f"Foreclosure amount (valid to {format_date(quote.valid_until)})",
                format_inr(fore.total) if fore.total is not None else "Not confirmed: unpaid charges unknown",
            ]
        )

    sources = [
        source("loans", f"{loan.loan_id} foreclosure quote {quote.quote_date}", quote.as_of),
        *[clause_source(c) for c in (pp, fc) if c],
    ]
    if outstanding is not None:
        sources.append(source("payments", f"{loan.loan_id} outstanding charges", outstanding.as_of))
    notes = clause_notes((pp, pp_gap), (fc, fc_gap)) + ([charges_gap] if charges_gap else [])
    status = clause_status(pp, fc)
    if outstanding is None:
        status = ToolStatus.DEGRADED
    return ToolResult(
        status=status,
        data={
            "loan_id": loan.loan_id,
            "part_prepayment": (
                {"min_amount": part.min_amount, "charge_pct": part.charge_pct, "clause_id": part.clause_id}
                if part
                else None
            ),
            "foreclosure": (
                {
                    "allowed": fore.allowed,
                    "eligible_from": fore.eligible_from.isoformat(),
                    "charge_pct": fore.charge_pct,
                    "charge": fore.charge,
                    "principal": fore.principal,
                    "interest_accrued": fore.interest,
                    "unpaid_charges": fore.unpaid_charges,
                    "total": fore.total,
                    "valid_until": quote.valid_until.isoformat(),
                    "clause_id": fore.clause_id,
                }
                if fore
                else None
            ),
        },
        sources=sources,
        notes=notes,
        card=Card(kind="kv", title="Your prepayment options", rows=rows),
    )


async def propose_part_prepayment(args: PrepaymentArgs, deps: ToolDeps) -> ToolResult:
    """Prepare a part-prepayment request for the customer to approve. Nothing is submitted here."""
    loan, (clause, gap), profile = await asyncio.gather(
        deps.loans.primary_loan(deps.ctx), clause_or_none(deps, "part_prepayment"), deps.crm.profile(deps.ctx)
    )
    if clause is None:
        # The charge must be known before the customer agrees to anything.
        return ToolResult(status=ToolStatus.UNAVAILABLE, error="can't confirm the prepayment charge", notes=[gap])
    terms = part_prepayment_terms(clause, loan, args.amount)
    refusal = None
    if not terms.allowed:
        refusal = f"the minimum part-prepayment is {format_inr(terms.min_amount)} (clause {terms.clause_id})"
    elif args.amount >= loan.outstanding_principal:
        refusal = "that's the whole outstanding amount, which is a foreclosure rather than a part-prepayment"
    if refusal:
        return ToolResult(
            status=clause_status(clause),
            data={"allowed": False, "amount": args.amount, "reason": refusal},
            sources=[clause_source(clause)],
            notes=clause_notes((clause, gap)),
        )

    charge = f"{format_inr(terms.charge)} ({terms.clause_id})"
    effect = (
        "keeping your EMI and shortening the loan"
        if args.mode == "reduce_tenure"
        else "keeping your tenure and lowering the EMI"
    )
    cost = "free of charge" if terms.charge == 0 else f"with a charge of {format_inr(terms.charge)}"
    otp = deps.pack.requires_otp("part_prepayment")
    code_step = f" I'll then send a code to your mobile ending {profile.mobile_last4}." if otp else ""
    proposal = Proposal(
        action="part_prepayment",
        account_id=loan.loan_id,
        params={
            "amount": args.amount,
            "mode": args.mode,
            "charge": terms.charge,
            "clause_id": terms.clause_id,
            "account_last4": profile.mandate_last4,
        },
        title="Part-prepayment request",
        rows=[
            ["Loan", loan.loan_id],
            ["Amount", format_inr(args.amount)],
            ["Option", MODE_LABELS[args.mode]],
            ["Charge", charge],
            ["Paid from", f"EMI mandate account ending {profile.mandate_last4}"],
        ]
        + ([["Verification", f"Code to mobile ending {profile.mobile_last4}"]] if otp else []),
        # Spoken as well as shown: it avoids the words a reply would use ("yes", "no", "go ahead"),
        # which the voice echo guard would otherwise take for the bot's own voice.
        prompt=(
            f"I'll place a part-prepayment of {format_inr(args.amount)} on loan {loan.loan_id}, {effect}, {cost}. "
            f"Shall I submit it?{code_step}"
        ),
        requires_otp=otp,
        otp_to=profile.mobile_last4 if otp else None,
    )
    return ToolResult(
        status=clause_status(clause),
        data={"allowed": True, "amount": args.amount, "mode": args.mode, "charge": terms.charge},
        sources=[
            _loan_source(loan.loan_id, loan.as_of),
            clause_source(clause),
            source("crm", "contact", profile.as_of),
        ],
        notes=clause_notes((clause, gap)),
        card=Card(kind="confirm", title=proposal.title, rows=proposal.rows),
        proposal=proposal,
    )


LOAN_TOOLS = [
    ToolSpec(
        "get_loan_summary",
        "Customer's current loan: outstanding, rate, EMI, tenure, next EMI date.",
        NoArgs,
        get_loan_summary,
    ),
    ToolSpec(
        "get_rate_history",
        "Interest rate changes on the loan, with the EMI in each period and the rate-reset policy clause.",
        NoArgs,
        get_rate_history,
        rules=("rate_reset",),
    ),
    ToolSpec(
        "simulate_prepayment",
        "Exact interest saved by a part-prepayment made today, with the applicable charge from policy.",
        PrepaymentArgs,
        simulate_prepayment,
        rules=("part_prepayment",),
    ),
    ToolSpec(
        "get_prepayment_options",
        "The customer's options to pay early: part-prepayment terms, and whether and for how much the loan "
        "can be foreclosed today (lock-in, charge, accrued interest, unpaid charges).",
        NoArgs,
        get_prepayment_options,
        rules=("part_prepayment", "foreclosure"),
    ),
    ToolSpec(
        "propose_part_prepayment",
        "Prepare a part-prepayment request for the customer to confirm. Use only when the customer asks to "
        "make a prepayment, not to explore one. It does not submit anything.",
        PrepaymentArgs,
        propose_part_prepayment,
        rules=("part_prepayment",),
        actions=("part_prepayment",),
    ),
]
