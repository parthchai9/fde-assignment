"""Loan-servicing tools (J1). Read tools call Loan Management; figures come from finance.py."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing import finance
from servicing.finance import format_inr
from servicing.tools.base import Card, Source, ToolDeps, ToolResult, ToolSpec, ToolStatus


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PrepaymentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float = Field(gt=0, description="Prepayment amount in rupees")
    mode: Literal["reduce_tenure", "reduce_emi"] = Field(
        "reduce_tenure", description="Keep the EMI and shorten the loan, or keep the tenure and lower the EMI"
    )


def _loan_source(loan_id: str, as_of: object) -> Source:
    return Source(system="loans", record=loan_id, as_of=str(as_of))


async def get_loan_summary(_: NoArgs, deps: ToolDeps) -> ToolResult:
    loan = await deps.loans.primary_loan(deps.customer_id)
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
    loan = await deps.loans.primary_loan(deps.customer_id)
    hist = await deps.loans.rate_history(deps.customer_id, loan.loan_id)
    changes = hist.changes
    latest = changes[-1]
    previous = changes[-2] if len(changes) > 1 else None
    return ToolResult(
        status=ToolStatus.OK,
        data={
            "loan_id": loan.loan_id,
            "changes": [c.model_dump(mode="json") for c in changes],
            "latest_change": latest.model_dump(mode="json"),
            "previous": previous.model_dump(mode="json") if previous else None,
        },
        sources=[_loan_source(loan.loan_id, hist.as_of)],
        card=Card(
            kind="table",
            title="Interest rate history",
            columns=["Effective", "Rate", "EMI", "Reason"],
            rows=[
                [c.effective.isoformat(), f"{c.annual_rate_pct:.2f}%", format_inr(c.emi), c.reason]
                for c in changes
            ],
        ),
    )


async def simulate_prepayment(args: PrepaymentArgs, deps: ToolDeps) -> ToolResult:
    loan = await deps.loans.primary_loan(deps.customer_id)
    try:
        sim = finance.simulate_prepayment(
            loan.outstanding_principal, loan.annual_rate_pct, loan.remaining_months, args.amount, args.mode
        )
    except ValueError as exc:
        return ToolResult(status=ToolStatus.UNAVAILABLE, error=str(exc))
    months_saved = sim.current_months - sim.new_months
    rows = [
        ["Prepayment", format_inr(sim.amount)],
        ["Option", "Keep EMI, shorten loan" if sim.mode == "reduce_tenure" else "Keep tenure, lower EMI"],
        ["EMI", f"{format_inr(sim.current_emi)} → {format_inr(sim.new_emi)}"],
        ["Tenure", f"{sim.current_months} → {sim.new_months} months"],
        ["Interest saved", format_inr(sim.interest_saved)],
    ]
    return ToolResult(
        status=ToolStatus.OK,
        data={
            "loan_id": loan.loan_id,
            "mode": sim.mode,
            "amount": sim.amount,
            "current_emi": round(sim.current_emi, 2),
            "new_emi": round(sim.new_emi, 2),
            "months_saved": months_saved,
            "interest_saved": round(sim.interest_saved, 2),
        },
        sources=[
            _loan_source(loan.loan_id, loan.as_of),
            Source(system="calculator", record="amortisation: EMI = P·r·(1+r)^n / ((1+r)^n − 1)"),
        ],
        card=Card(kind="kv", title="Prepayment simulation (indicative)", rows=rows),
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
        "Interest rate changes on the loan, with the EMI in each period.",
        NoArgs,
        get_rate_history,
        filler="Let me check your rate history.",
    ),
    ToolSpec(
        "simulate_prepayment",
        "Exact interest saved by a part-prepayment made today.",
        PrepaymentArgs,
        simulate_prepayment,
    ),
]
