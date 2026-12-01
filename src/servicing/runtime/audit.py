"""Append-only audit trail for customer actions (ADR-0008).

In memory for the local demo. Production: an append-only store with integrity hashing and
regulated retention. Records hold the last digits of contact details only, never full values.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

log = logging.getLogger("servicing.audit")

Outcome = Literal["done", "failed", "unknown", "cancelled", "otp_failed", "expired"]


class AuditRecord(BaseModel):
    at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="milliseconds"))
    session_id: str
    customer_id: str
    proposal_id: str
    action: str
    account_id: str
    params: dict[str, Any]
    outcome: Outcome
    idempotency_key: str | None = None
    confirmed_via: Literal["button", "utterance"] | None = None
    utterance: str | None = None  # what the customer said to confirm, when by voice or text
    otp: Literal["passed", "failed", "not_required"] | None = None
    request_id: str | None = None
    reconciled: bool = False
    reason: str | None = None


class AuditLog(Protocol):
    def append(self, record: AuditRecord) -> None: ...
    def recent(self, n: int) -> Sequence[AuditRecord]: ...


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._records: list[AuditRecord] = []

    def append(self, record: AuditRecord) -> None:
        self._records.append(record.model_copy(deep=True))
        log.info(
            "audit action=%s outcome=%s customer=%s request=%s key=%s via=%s otp=%s",
            record.action,
            record.outcome,
            record.customer_id,
            record.request_id,
            record.idempotency_key,
            record.confirmed_via,
            record.otp,
        )

    def recent(self, n: int) -> list[AuditRecord]:
        return [r.model_copy(deep=True) for r in self._records[-n:]]
