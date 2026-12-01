"""Mock Payments system: payments due on each account (loan EMIs, card bills), failures and
bounce charges (synthetic). Shared by the loans and cards workflows.

EMI amounts are the loan's EMI for each rate period, so they match the Loan Management mock.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import FastAPI, Header, HTTPException

from servicing.finance import emi
from servicing.mocks.calendar import BUSINESS_DATE
from servicing.mocks.faults import NO_TELEMETRY, FaultInjector

SYSTEM = "payments"
LATENCY = {"payments": 0.3, "charges": 0.2}

_EMI_C001_OLD = round(emi(2_485_000, 8.50, 180), 2)
_EMI_C001_NEW = round(emi(2_485_000, 9.25, 180), 2)
_EMI_C002 = round(emi(4_100_000, 8.75, 240), 2)

_REASONS = {
    "insufficient_funds": "Insufficient funds in the account",
    "lender_technical_error": "Mandate processing error at the lender",
}


def _ok(pid: str, account: str, due: str, amount: float, paid_on: str | None = None) -> dict:
    return {
        "payment_id": pid,
        "account_id": account,
        "due_date": due,
        "amount": amount,
        "paid_on": paid_on or due,
        "status": "success",
        "failure_reason": None,
        "bounce_charge": 0,
        "charge_status": None,
        "recovered_on": None,
    }


def _failed(pid: str, account: str, due: str, amount: float, reason: str, charge_status: str, recovered: str) -> dict:
    return {
        **_ok(pid, account, due, amount, paid_on=recovered),
        "status": "failed",
        "failure_reason": reason,
        "bounce_charge": 590,
        "charge_status": charge_status,
        "recovered_on": recovered,
    }


_PAYMENTS: dict[str, list[dict]] = {
    "C001": [
        _ok("PMT-7101", "HL-20931", "2026-05-05", _EMI_C001_OLD),
        _ok("PMT-7188", "HL-20931", "2026-06-05", _EMI_C001_OLD),
        _failed("PMT-7254", "HL-20931", "2026-07-05", _EMI_C001_OLD, "insufficient_funds", "paid", "2026-07-08"),
        _ok("PMT-7319", "HL-20931", "2026-08-05", _EMI_C001_OLD),
        _failed(
            "PMT-7402", "HL-20931", "2026-09-05", _EMI_C001_OLD, "lender_technical_error", "outstanding", "2026-09-07"
        ),
        _ok("PMT-7477", "HL-20931", "2026-10-05", _EMI_C001_OLD),
        _ok("PMT-7550", "HL-20931", "2026-11-05", _EMI_C001_NEW),
        # Card bills: the October bill was paid two days after its due date.
        _ok("PMT-9204", "CC-4417", "2026-10-04", 18_240.00),
        _ok("PMT-9318", "CC-4417", "2026-11-04", 21_684.00, paid_on="2026-11-06"),
    ],
    "C002": [
        _ok("PMT-8811", "HL-31877", "2026-09-10", _EMI_C002),
        _ok("PMT-8890", "HL-31877", "2026-10-10", _EMI_C002),
        _ok("PMT-8964", "HL-31877", "2026-11-10", _EMI_C002),
        _ok("PMT-9871", "CC-5208", "2026-10-08", 9_420.00),
        _ok("PMT-9935", "CC-5208", "2026-11-08", 12_655.00, paid_on="2026-11-10"),
    ],
}


def _months_back(d: date, months: int) -> date:
    m = d.month - months
    y = d.year + (m - 1) // 12
    return date(y, (m - 1) % 12 + 1, 1)


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock Payments (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)

    def owned(customer_id: str, account_id: str) -> list[dict]:
        rows = [p for p in _PAYMENTS.get(customer_id, []) if p["account_id"] == account_id]
        if not rows:
            raise HTTPException(404, "account not found")
        return rows

    @app.get("/accounts/{account_id}/payments")
    async def payments(account_id: str, months: int = 6, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["payments"])
        since = _months_back(BUSINESS_DATE, months)
        rows = [
            {**p, "failure_text": _REASONS.get(p["failure_reason"] or "")}
            for p in owned(x_customer_id, account_id)
            if date.fromisoformat(p["due_date"]) >= since
        ]
        return {
            "account_id": account_id,
            "business_date": BUSINESS_DATE.isoformat(),
            "since": since.isoformat(),
            "payments": rows,
            "as_of": datetime.now(UTC).isoformat(timespec="seconds"),
        }

    @app.get("/accounts/{account_id}/charges/outstanding")
    async def outstanding(account_id: str, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["charges"])
        items = [
            {"payment_id": p["payment_id"], "kind": "bounce_charge", "amount": p["bounce_charge"]}
            for p in owned(x_customer_id, account_id)
            if p["charge_status"] == "outstanding"
        ]
        return {
            "account_id": account_id,
            "items": items,
            "total": sum(i["amount"] for i in items),
            "as_of": datetime.now(UTC).isoformat(timespec="seconds"),
        }

    return app
