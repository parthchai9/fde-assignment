"""Mock Service Operations: where customer requests (disputes, prepayments, fee reversals) are raised.
Shared by the loans and cards workflows.

Writes are idempotent: the caller sends an Idempotency-Key, and replaying a key returns the
original request instead of creating another (ADR-0006). Requests can be looked up by key, so
a caller whose reply was lost can find out whether the request was made.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from servicing.mocks.calendar import BUSINESS_DATE, add_working_days
from servicing.mocks.faults import NO_TELEMETRY, FaultInjector

SYSTEM = "serviceops"
# The write is slowest. Under the "slow" fault it exceeds the gateway's call timeout after
# committing, which is how the demo shows a lost reply being reconciled.
LATENCY = {"create": 0.6, "lookup": 0.1, "list": 0.15}
DISPUTE_SLA_WORKING_DAYS = 7
REVERSAL_CREDIT_WORKING_DAYS = 3
# One open request per disputed item: the param that identifies the item, per request type.
UNIQUE_OPEN = {"payment_dispute": "payment_id", "fee_reversal": "fee_id"}


class NewRequest(BaseModel):
    type: Literal["payment_dispute", "part_prepayment", "fee_reversal"]
    account_id: str
    params: dict[str, Any]


def _outcome(type_: str) -> tuple[str, dict]:
    if type_ == "payment_dispute":
        return "open", {"respond_by": add_working_days(BUSINESS_DATE, DISPUTE_SLA_WORKING_DAYS).isoformat()}
    if type_ == "fee_reversal":
        return "approved", {"credit_on": add_working_days(BUSINESS_DATE, REVERSAL_CREDIT_WORKING_DAYS).isoformat()}
    return "scheduled", {"debit_on": (BUSINESS_DATE + timedelta(days=2)).isoformat()}


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock Service Operations (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)
    requests: dict[str, dict] = {}
    by_key: dict[tuple[str, str], str] = {}  # (customer, idempotency key) -> request id

    def view(record: dict) -> dict:
        return {k: v for k, v in record.items() if k != "customer_id"}

    @app.post("/requests", status_code=201)
    async def create(body: NewRequest, x_customer_id: str = Header(), idempotency_key: str = Header()):
        faults.check(SYSTEM)  # injected failures happen before anything is written
        existing = by_key.get((x_customer_id, idempotency_key))
        if existing is not None:
            record = requests[existing]
            if record["type"] != body.type or record["params"] != body.params:
                raise HTTPException(422, "idempotency key reused with a different request")
            await faults.delay(SYSTEM, LATENCY["create"])
            return JSONResponse({**view(record), "replayed": True}, status_code=200)
        if (item := UNIQUE_OPEN.get(body.type)) is not None:
            for r in requests.values():
                if (
                    r["customer_id"] == x_customer_id
                    and r["type"] == body.type
                    and r["params"].get(item) == body.params.get(item)
                    and r["status"] in ("open", "approved")
                ):
                    noun = "dispute" if body.type == "payment_dispute" else "reversal"
                    raise HTTPException(409, f"{noun} {r['request_id']} is already open for this item")

        request_id = f"SR-{10001 + len(requests)}"
        status, details = _outcome(body.type)
        record = {
            "request_id": request_id,
            "customer_id": x_customer_id,
            "type": body.type,
            "account_id": body.account_id,
            "params": body.params,
            "status": status,
            "created_on": BUSINESS_DATE.isoformat(),
            "details": details,
            "idempotency_key": idempotency_key,
        }
        requests[request_id] = record
        by_key[(x_customer_id, idempotency_key)] = request_id
        await faults.delay(SYSTEM, LATENCY["create"])  # after the commit: a timeout here means "done, reply lost"
        return {**view(record), "replayed": False}

    @app.get("/requests/by-key/{key}")
    async def lookup(key: str, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["lookup"])
        request_id = by_key.get((x_customer_id, key))
        if request_id is None:
            raise HTTPException(404, "no request with that key")
        return view(requests[request_id])

    @app.get("/requests")
    async def list_requests(x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["list"])
        mine = [view(r) for r in requests.values() if r["customer_id"] == x_customer_id]
        return {"requests": mine[::-1]}

    return app
