"""Session state behind a store interface (ADR-0009). In-memory now; Redis is the production backend."""

from __future__ import annotations

import uuid
from typing import Literal, Protocol

from pydantic import BaseModel

from servicing.runtime.messages import Message
from servicing.tools.base import Proposal


class PendingAction(BaseModel):
    """A proposal awaiting the customer's approval (ADR-0008). Lives in the session, so any
    instance can pick up the customer's "yes" (ADR-0009)."""

    id: str
    proposal: Proposal
    created_at: float  # epoch seconds; proposals expire
    stage: Literal["confirm", "otp"] = "confirm"
    idempotency_key: str | None = None
    otp: str | None = None  # stub one-time code; a real one lives with the OTP provider, not here
    otp_attempts: int = 0
    confirmed_via: Literal["button", "utterance"] | None = None
    utterance: str | None = None


class Session(BaseModel):
    id: str
    customer_id: str
    pack_id: str  # the active workflow pack (ADR-0007)
    pack_ids: list[str]  # the packs this customer may switch to, from their products
    version: int = 0
    history: list[Message] = []
    pending_action: PendingAction | None = None


class VersionConflict(Exception):
    """Another writer saved this session since it was loaded."""


class SessionStore(Protocol):
    async def create(self, customer_id: str, pack_id: str, pack_ids: list[str] | None = None) -> Session: ...
    async def get(self, session_id: str) -> Session | None: ...
    async def save(self, session: Session) -> Session: ...


class InMemorySessionStore:
    """Copies on read and write, so callers can't rely on shared objects (as with a real external store)."""

    def __init__(self) -> None:
        self._data: dict[str, Session] = {}

    async def create(self, customer_id: str, pack_id: str, pack_ids: list[str] | None = None) -> Session:
        session = Session(id=uuid.uuid4().hex, customer_id=customer_id, pack_id=pack_id, pack_ids=pack_ids or [pack_id])
        self._data[session.id] = session.model_copy(deep=True)
        return session

    async def get(self, session_id: str) -> Session | None:
        found = self._data.get(session_id)
        return found.model_copy(deep=True) if found else None

    async def save(self, session: Session) -> Session:
        current = self._data.get(session.id)
        if current is None or current.version != session.version:
            raise VersionConflict(session.id)
        saved = session.model_copy(deep=True, update={"version": session.version + 1})
        self._data[session.id] = saved
        return saved.model_copy(deep=True)
