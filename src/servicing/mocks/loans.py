"""Mock Loan Management system (synthetic data). A separate HTTP service in spirit (ADR-0006).

The caller's identity arrives in X-Customer-Id (injected by the gateway, never by the LLM).
Records the caller doesn't own return 404, so their existence isn't revealed (ADR-0008).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi import FastAPI, Header, HTTPException

from servicing.finance import emi
from servicing.mocks.calendar import BUSINESS_DATE
from servicing.mocks.faults import NO_TELEMETRY, FaultInjector

SYSTEM = "loans"

# Synthetic. Each loan's EMI per rate period is computed on today's outstanding and tenure,
# a deliberate simplification for the demo data.
_LOANS: dict[str, dict] = {
    "HL-20931": {
        "customer_id": "C001",
        "product": "Home loan (floating rate)",
        "rate_type": "floating",
        "borrower_type": "individual",
        "outstanding_principal": 2_485_000,
        "annual_rate_pct": 9.25,
        "remaining_months": 180,
        "disbursed_on": "2025-06-01",
        "last_emi_date": "2026-11-05",
        "next_emi_date": "2026-12-05",
        "rate_history": [
            {"effective": "2025-06-01", "annual_rate_pct": 8.50, "reason": "Sanction rate"},
            {"effective": "2026-11-01", "annual_rate_pct": 9.25, "reason": "Benchmark reset (+0.75%)"},
        ],
    },
    "HL-31877": {
        "customer_id": "C002",
        "product": "Home loan (floating rate)",
        "rate_type": "floating",
        "borrower_type": "individual",
        "outstanding_principal": 4_100_000,
        "annual_rate_pct": 8.75,
        "remaining_months": 240,
        "disbursed_on": "2026-08-01",  # recent: still inside the foreclosure lock-in
        "last_emi_date": "2026-11-10",
        "next_emi_date": "2026-12-10",
        "rate_history": [
            {"effective": "2026-08-01", "annual_rate_pct": 8.75, "reason": "Sanction rate"},
        ],
    },
}

# Simulated latencies (seconds) before scaling; rate history is the slow call.
LATENCY = {"list_loans": 0.15, "rate_history": 0.6, "foreclosure_quote": 0.4}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _loan_view(loan_id: str, loan: dict) -> dict:
    return {
        "loan_id": loan_id,
        "product": loan["product"],
        "rate_type": loan["rate_type"],
        "borrower_type": loan["borrower_type"],
        "outstanding_principal": loan["outstanding_principal"],
        "annual_rate_pct": loan["annual_rate_pct"],
        "remaining_months": loan["remaining_months"],
        "current_emi": round(emi(loan["outstanding_principal"], loan["annual_rate_pct"], loan["remaining_months"]), 2),
        "disbursed_on": loan["disbursed_on"],
        "next_emi_date": loan["next_emi_date"],
        "as_of": _now(),
    }


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock Loan Management (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)

    def owned(loan_id: str, customer_id: str) -> dict:
        loan = _LOANS.get(loan_id)
        if loan is None or loan["customer_id"] != customer_id:
            raise HTTPException(404, "loan not found")
        return loan

    @app.get("/loans")
    async def list_loans(x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["list_loans"])
        return {"loans": [_loan_view(i, loan) for i, loan in _LOANS.items() if loan["customer_id"] == x_customer_id]}

    @app.get("/loans/{loan_id}/rate-history")
    async def rate_history(loan_id: str, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["rate_history"])
        loan = owned(loan_id, x_customer_id)
        p, n = loan["outstanding_principal"], loan["remaining_months"]
        changes = [{**c, "emi": round(emi(p, c["annual_rate_pct"], n), 2)} for c in loan["rate_history"]]
        return {"loan_id": loan_id, "changes": changes, "as_of": _now()}

    @app.get("/loans/{loan_id}/foreclosure-quote")
    async def foreclosure_quote(loan_id: str, x_customer_id: str = Header()) -> dict:
        """Principal and interest accrued since the last EMI, as of the business date. Charges and
        penalties are not this system's concern: policy and payments supply those."""
        await faults.before(SYSTEM, LATENCY["foreclosure_quote"])
        loan = owned(loan_id, x_customer_id)
        days = (BUSINESS_DATE - date.fromisoformat(loan["last_emi_date"])).days
        interest = loan["outstanding_principal"] * loan["annual_rate_pct"] / 100 * days / 365
        return {
            "loan_id": loan_id,
            "quote_date": BUSINESS_DATE.isoformat(),
            "valid_until": (date.fromisoformat(loan["next_emi_date"]) - timedelta(days=1)).isoformat(),
            "principal_outstanding": loan["outstanding_principal"],
            "interest_accrued": round(interest, 2),
            "interest_days": days,
            "as_of": _now(),
        }

    return app
