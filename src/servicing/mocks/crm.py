"""Mock CRM: customer profile, contact details and products held (synthetic).

Holds the registered mobile used to deliver one-time codes and the EMI mandate account.
Full values stay in this system and the adapter; tools and the model see only the last digits.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI, Header, HTTPException

from servicing.mocks.faults import NO_TELEMETRY, FaultInjector

SYSTEM = "crm"
LATENCY = {"profile": 0.12}

_CUSTOMERS: dict[str, dict] = {
    "C001": {
        "name": "Asha Rao",
        "segment": "retail",
        "mobile": "+919845014821",
        "email": "asha.rao@example.com",
        "mandate_account": "50100023413310",
        "preferred_language": "en",
        "products": [
            {"type": "home_loan", "account_id": "HL-20931"},
            {"type": "credit_card", "account_id": "CC-4417"},
        ],
    },
    "C002": {
        "name": "Vikram Shah",
        "segment": "retail",
        "mobile": "+919820077352",
        "email": "vikram.shah@example.com",
        "mandate_account": "60200019876604",
        "preferred_language": "en",
        "products": [
            {"type": "home_loan", "account_id": "HL-31877"},
            {"type": "credit_card", "account_id": "CC-5208"},
        ],
    },
}


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock CRM (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)

    @app.get("/customers/me")
    async def profile(x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["profile"])
        customer = _CUSTOMERS.get(x_customer_id)
        if customer is None:
            raise HTTPException(404, "customer not found")
        return {"customer_id": x_customer_id, **customer, "as_of": datetime.now(UTC).isoformat(timespec="seconds")}

    return app
