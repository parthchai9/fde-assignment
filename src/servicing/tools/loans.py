"""Loan-servicing tools (J1). Figures come from finance.py and policy values from the Policy system.

Independent backend calls run in parallel. If the Policy system fails, the answer still
carries the loan figures and says what couldn't be confirmed (partial answer, ADR-0006).
"""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing import finance
from servicing.finance import format_inr
from servicing.gateway.adapters.policy import Clause
from servicing.gateway.core import BackendError
from servicing.rules.prepayment import part_prepayment_terms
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


def _clause_source(clause: Clause) -> Source:
    return Source(
        system="policy",
        record=f"{clause.clause_id} v{clause.version} (synthetic)",
        as_of=clause.fetched_at.isoformat(timespec="seconds"),
        stale=clause.stale,
    )


async def _clause_or_none(deps: ToolDeps, clause_id: str) -> tuple[Clause | None, str | None]:
    """A policy failure shouldn't sink the whole answer: return the gap as a note instead."""
    try:
        return await deps.policy.clause(deps.ctx, clause_id), None
    except BackendError as exc:
        return None, f"Policy system unavailable ({exc.reason}); clause {clause_id} not checked."


def _status(clause: Clause | None) -> ToolStatus:
    return ToolStatus.OK if clause is not None and not clause.stale else ToolStatus.DEGRADED


def _notes(clause: Clause | None, gap: str | None) -> list[str]:
    if gap:
        return [gap]
    if clause is not None and clause.stale:
        return [
            f"Policy system unavailable; clause {clause.clause_id} is from a copy fetched at "
            f"{clause.fetched_at.isoformat(timespec='seconds')}."
        ]
    return []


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
        deps.loans.rate_history(deps.ctx, loan.loan_id), _clause_or_none(deps, "FR-2")
    )
    changes = hist.changes
    latest = changes[-1]
    previous = changes[-2] if len(changes) > 1 else None
    return ToolResult(
        status=_status(clause),
        data={
            "loan_id": loan.loan_id,
            "changes": [c.model_dump(mode="json") for c in changes],
            "latest_change": latest.model_dump(mode="json"),
            "previous": previous.model_dump(mode="json") if previous else None,
            "policy": {"clause_id": clause.clause_id, "text": clause.text} if clause else None,
        },
        sources=[_loan_source(loan.loan_id, hist.as_of)] + ([_clause_source(clause)] if clause else []),
        notes=_notes(clause, gap),
        card=Card(
            kind="table",
            title="Interest rate history",
            columns=["Effective", "Rate", "EMI", "Reason"],
            rows=[[c.effective.isoformat(), f"{c.annual_rate_pct:.2f}%", format_inr(c.emi), c.reason] for c in changes],
        ),
    )


async def simulate_prepayment(args: PrepaymentArgs, deps: ToolDeps) -> ToolResult:
    loan, (clause, gap) = await asyncio.gather(deps.loans.primary_loan(deps.ctx), _clause_or_none(deps, "PP-1"))
    terms = part_prepayment_terms(clause, loan, args.amount) if clause else None
    sources = [_loan_source(loan.loan_id, loan.as_of)] + ([_clause_source(clause)] if clause else [])

    if terms is not None and not terms.allowed:
        return ToolResult(
            status=_status(clause),
            data={
                "loan_id": loan.loan_id,
                "allowed": False,
                "amount": args.amount,
                "reason": terms.reason,
                "min_amount": terms.min_amount,
                "clause_id": terms.clause_id,
            },
            sources=sources,
            notes=_notes(clause, gap),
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
        status=_status(clause),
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
        notes=_notes(clause, gap),
        card=Card(
            kind="kv",
            title="Prepayment simulation (indicative)",
            rows=[
                ["Prepayment", format_inr(sim.amount)],
                ["Option", "Keep EMI, shorten loan" if sim.mode == "reduce_tenure" else "Keep tenure, lower EMI"],
                ["EMI", f"{format_inr(sim.current_emi)} → {format_inr(sim.new_emi)}"],
                ["Tenure", f"{sim.current_months} → {sim.new_months} months"],
                ["Interest saved", format_inr(sim.interest_saved)],
                ["Prepayment charge", charge_row],
            ],
        ),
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
        filler="Let me check your rate history.",
    ),
    ToolSpec(
        "simulate_prepayment",
        "Exact interest saved by a part-prepayment made today, with the applicable charge from policy.",
        PrepaymentArgs,
        simulate_prepayment,
    ),
]
