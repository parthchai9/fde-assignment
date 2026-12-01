"""Mock Policy Knowledge system: versioned, structured product clauses (synthetic).

Clauses are data with parameters, evaluated by rule code (ADR-0005), not passages for
retrieval. Every value here is synthetic and labelled as such; none is real regulation.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from servicing.mocks.faults import FaultInjector

SYSTEM = "policy"
LATENCY = {"clause": 0.25}

_CLAUSES: dict[str, dict] = {
    "FR-2": {
        "title": "Floating-rate reset",
        "text": (
            "Floating-rate loans are linked to the lender's benchmark rate. When the benchmark changes, "
            "the loan rate is reset and the EMI is recalculated; the remaining tenure is unchanged unless "
            "the customer asks otherwise."
        ),
        "params": {},
        "effective_from": "2024-04-01",
        "version": "3",
    },
    "PP-1": {
        "title": "Part-prepayment",
        "text": (
            "Individual borrowers on floating-rate loans pay no charge on part-prepayments. Other loans "
            "pay a charge of 2% of the amount prepaid. The minimum part-prepayment is ₹10,000."
        ),
        "params": {"charge_pct_individual_floating": 0.0, "charge_pct_other": 2.0, "min_amount": 10_000},
        "effective_from": "2024-04-01",
        "version": "2",
    },
    "BC-1": {
        "title": "Bounce charges",
        "text": (
            "A bounce charge of ₹590 (including GST) applies when an EMI debit fails for a reason on the "
            "customer's side, such as insufficient funds or a cancelled mandate. No charge applies when the "
            "failure is caused by an error at the lender or its bank; a charge applied in that case is "
            "reversed on request made within 180 days of the failed debit."
        ),
        "params": {
            "charge": 590,
            "customer_reasons": ["insufficient_funds", "mandate_cancelled", "account_closed"],
            "reversal_window_days": 180,
        },
        "effective_from": "2024-04-01",
        "version": "1",
    },
    "FC-1": {
        "title": "Foreclosure",
        "text": (
            "A loan can be foreclosed after a lock-in of 12 months from first disbursement. Individual "
            "borrowers on floating-rate loans pay no foreclosure charge; other loans pay 4% of the principal "
            "outstanding. The foreclosure amount is the principal outstanding, plus interest accrued since "
            "the last EMI, plus any unpaid charges."
        ),
        "params": {"lock_in_months": 12, "charge_pct_individual_floating": 0.0, "charge_pct_other": 4.0},
        "effective_from": "2024-04-01",
        "version": "1",
    },
}


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock Policy Knowledge (synthetic)")
    faults.register(SYSTEM)

    @app.get("/clauses/{clause_id}")
    async def clause(clause_id: str) -> dict:
        await faults.before(SYSTEM, LATENCY["clause"])
        found = _CLAUSES.get(clause_id)
        if found is None:
            raise HTTPException(404, "clause not found")
        return {"clause_id": clause_id, "synthetic": True, **found}

    return app
