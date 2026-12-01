"""Service Operations requests, for any product: shared by every workflow pack."""

from __future__ import annotations

from datetime import UTC, datetime

from servicing.finance import format_date
from servicing.gateway.adapters.serviceops import ServiceRequest
from servicing.tools.base import Card, NoArgs, ToolDeps, ToolResult, ToolSpec, ToolStatus
from servicing.tools.common import source

LABELS = {"payment_dispute": "Charge dispute", "part_prepayment": "Part-prepayment", "fee_reversal": "Fee reversal"}
NEXT_STEP = {"respond_by": "Reply by", "debit_on": "Debit on", "credit_on": "Credit by"}


def _next_step(r: ServiceRequest) -> str:
    return next((f"{label} {format_date(r.details[k])}" for k, label in NEXT_STEP.items() if k in r.details), "")


async def get_service_requests(_: NoArgs, deps: ToolDeps) -> ToolResult:
    requests = await deps.serviceops.requests(deps.ctx)
    rows = [[r.request_id, LABELS.get(r.type, r.type), r.status, _next_step(r)] for r in requests]
    return ToolResult(
        status=ToolStatus.OK,
        data={"requests": [r.model_dump(mode="json") for r in requests]},
        sources=[source("serviceops", "customer requests", datetime.now(UTC).isoformat(timespec="seconds"))],
        card=Card(kind="table", title="Your service requests", columns=["Request", "Type", "Status", "Next"], rows=rows)
        if rows
        else None,
    )


REQUEST_TOOLS = [
    ToolSpec(
        "get_service_requests",
        "The customer's service requests (disputes, prepayment requests, fee reversals) and their status.",
        NoArgs,
        get_service_requests,
    ),
]
