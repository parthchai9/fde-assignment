"""The actions customers can take, and how each is submitted and reported (ADR-0008).

Whether an action needs a one-time code is set here for now; it moves to pack config (ADR-0007).
"""

from __future__ import annotations

from servicing.finance import format_date, format_inr
from servicing.gateway.adapters.serviceops import ServiceRequest, Submission
from servicing.runtime.actions import ActionSpec
from servicing.tools.base import Proposal, ToolDeps


async def submit_to_service_ops(proposal: Proposal, deps: ToolDeps, idempotency_key: str) -> Submission:
    return await deps.serviceops.submit(deps.ctx, proposal.action, proposal.loan_id, proposal.params, idempotency_key)


def _dispute_done(p: Proposal, r: ServiceRequest) -> str:
    return (
        f"Done. I've raised dispute {r.request_id} to reverse the {format_inr(p.params['charge'])} bounce charge "
        f"on your EMI due {format_date(p.params['due_date'])}. Service Operations will reply by "
        f"{format_date(r.details['respond_by'])}."
    )


def _prepayment_done(p: Proposal, r: ServiceRequest) -> str:
    return (
        f"Done. Part-prepayment request {r.request_id} is booked: {format_inr(p.params['amount'])} will be "
        f"debited from your account ending {p.params['account_last4']} on {format_date(r.details['debit_on'])}."
    )


ACTIONS: dict[str, ActionSpec] = {
    spec.name: spec
    for spec in (
        ActionSpec(
            "payment_dispute", "dispute", requires_otp=False, submit=submit_to_service_ops, done_text=_dispute_done
        ),
        # Moves money: confirmation plus a one-time code.
        ActionSpec(
            "part_prepayment",
            "part-prepayment request",
            requires_otp=True,
            submit=submit_to_service_ops,
            done_text=_prepayment_done,
        ),
    )
}
