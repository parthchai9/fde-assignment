"""Mock Policy Knowledge system: versioned, structured product clauses (synthetic).

Clauses are data with parameters, evaluated by rule code (ADR-0005), not passages for
retrieval. They are authored in each workflow pack's rules.yaml and seeded here at startup,
standing in for a policy system the business publishes to (ADR-0007). Every value is
synthetic and labelled as such; none is real regulation.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import FastAPI, HTTPException

from servicing.mocks.faults import NO_TELEMETRY, FaultInjector
from servicing.packs.model import ClauseConfig

SYSTEM = "policy"
LATENCY = {"clause": 0.25}


def create_app(faults: FaultInjector, clauses: Iterable[ClauseConfig]) -> FastAPI:
    app = FastAPI(title="Mock Policy Knowledge (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)
    by_id = {
        c.id: {
            "title": c.title,
            "text": c.text,
            "params": c.params,
            "effective_from": c.effective_from.isoformat(),
            "version": c.version,
        }
        for c in clauses
    }

    @app.get("/clauses/{clause_id}")
    async def clause(clause_id: str) -> dict:
        await faults.before(SYSTEM, LATENCY["clause"])
        found = by_id.get(clause_id)
        if found is None:
            raise HTTPException(404, "clause not found")
        return {"clause_id": clause_id, "synthetic": True, **found}

    return app
