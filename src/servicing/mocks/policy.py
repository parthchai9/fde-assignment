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
