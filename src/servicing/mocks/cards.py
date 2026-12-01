"""Mock Cards system: credit cards, statements and fees (synthetic). Added for the cards workflow.

Statement lines are categorised so a bill can be compared with the previous one. Totals are
the sum of their lines. Payments against each bill live in the shared Payments system.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import FastAPI, Header, HTTPException

from servicing.finance import add_months
from servicing.mocks.calendar import BUSINESS_DATE
from servicing.mocks.faults import NO_TELEMETRY, FaultInjector

SYSTEM = "cards"
LATENCY = {"cards": 0.12, "statements": 0.45, "fees": 0.2}


def _line(on: str, description: str, category: str, amount: float) -> dict:
    return {"date": on, "description": description, "category": category, "amount": amount}


def _statement(sid: str, start: str, end: str, due: str, lines: list[dict]) -> dict:
    return {
        "statement_id": sid,
        "period_from": start,
        "period_to": end,
        "statement_date": end,
        "due_date": due,
        "lines": lines,
        "total_due": round(sum(item["amount"] for item in lines), 2),
    }


def _fee(fid: str, statement: str, charged: str, related_due: str, waived: str | None = None) -> dict:
    return {
        "fee_id": fid,
        "type": "late_payment_fee",
        "description": "Late payment fee",
        "statement_id": statement,
        "amount": 750.0,
        "gst": 135.0,  # 18% GST on the fee
        "charged_on": charged,
        "related_due_date": related_due,  # the bill whose late payment caused it
        "waived_on": waived,
    }


_CARDS: dict[str, dict] = {
    "CC-4417": {
        "customer_id": "C001",
        "product": "Platinum credit card",
        "last4": "4417",
        "credit_limit": 300_000,
        "statements": [
            _statement(
                "ST-4417-2611",
                "2026-10-16",
                "2026-11-15",
                "2026-12-05",
                [
                    _line("2026-10-22", "Airline tickets (return)", "purchases", 14_820.00),
                    _line("2026-10-28", "Jewellery store", "purchases", 9_450.00),
                    _line("2026-11-02", "Grocery delivery", "purchases", 3_212.00),
                    _line("2026-11-09", "Restaurants", "purchases", 1_145.00),
                    _line("2026-11-15", "Late payment fee: October bill paid after its due date", "fees", 750.00),
                    _line("2026-11-15", "Finance charges: October bill paid after its due date", "interest", 873.30),
                    _line("2026-11-15", "GST on fees and finance charges", "taxes", 292.19),
                ],
            ),
            _statement(
                "ST-4417-2610",
                "2026-09-16",
                "2026-10-15",
                "2026-11-04",
                [
                    _line("2026-09-20", "Electronics store", "purchases", 12_499.00),
                    _line("2026-10-01", "Fuel", "purchases", 3_840.00),
                    _line("2026-10-09", "Grocery delivery", "purchases", 5_345.00),
                ],
            ),
        ],
        "fees": [_fee("FEE-4417-2611", "ST-4417-2611", "2026-11-15", "2026-11-04")],
    },
    "CC-5208": {
        "customer_id": "C002",
        "product": "Rewards credit card",
        "last4": "5208",
        "credit_limit": 150_000,
        "statements": [
            _statement(
                "ST-5208-2611",
                "2026-10-13",
                "2026-11-12",
                "2026-12-02",
                [
                    _line("2026-10-18", "Fuel", "purchases", 2_310.00),
                    _line("2026-10-30", "Pharmacy", "purchases", 1_240.00),
                    _line("2026-11-06", "Online shopping", "purchases", 4_875.00),
                    _line("2026-11-12", "Late payment fee: October bill paid after its due date", "fees", 750.00),
                    _line("2026-11-12", "Finance charges: October bill paid after its due date", "interest", 512.40),
                    _line("2026-11-12", "GST on fees and finance charges", "taxes", 227.23),
                ],
            ),
            _statement(
                "ST-5208-2610",
                "2026-09-13",
                "2026-10-12",
                "2026-11-08",
                [
                    _line("2026-09-15", "Electronics store", "purchases", 8_999.00),
                    _line("2026-09-27", "Fuel", "purchases", 2_156.00),
                    _line("2026-10-05", "Restaurants", "purchases", 1_500.00),
                ],
            ),
        ],
        "fees": [
            _fee("FEE-5208-2611", "ST-5208-2611", "2026-11-12", "2026-11-08"),
            # Waived earlier in the year: the once-a-year waiver is used up.
            _fee("FEE-5208-2606", "ST-5208-2606", "2026-06-12", "2026-06-08", waived="2026-06-20"),
        ],
    },
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def create_app(faults: FaultInjector) -> FastAPI:
    app = FastAPI(title="Mock Cards (synthetic)", telemetry=NO_TELEMETRY)
    faults.register(SYSTEM)

    def owned(card_id: str, customer_id: str) -> dict:
        card = _CARDS.get(card_id)
        if card is None or card["customer_id"] != customer_id:
            raise HTTPException(404, "card not found")
        return card

    @app.get("/cards")
    async def cards(x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["cards"])
        mine = [
            {"card_id": cid, **{k: c[k] for k in ("product", "last4", "credit_limit")}, "as_of": _now()}
            for cid, c in _CARDS.items()
            if c["customer_id"] == x_customer_id
        ]
        return {"cards": mine}

    @app.get("/cards/{card_id}/statements")
    async def statements(card_id: str, count: int = 2, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["statements"])
        card = owned(card_id, x_customer_id)
        return {"card_id": card_id, "statements": card["statements"][:count], "as_of": _now()}

    @app.get("/cards/{card_id}/fees")
    async def fees(card_id: str, months: int = 12, x_customer_id: str = Header()) -> dict:
        await faults.before(SYSTEM, LATENCY["fees"])
        card = owned(card_id, x_customer_id)
        since = add_months(BUSINESS_DATE, -months)
        return {
            "card_id": card_id,
            "business_date": BUSINESS_DATE.isoformat(),
            "since": since.isoformat(),
            "fees": [f for f in card["fees"] if date.fromisoformat(f["charged_on"]) >= since],
            "as_of": _now(),
        }

    return app
