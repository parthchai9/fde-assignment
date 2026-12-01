"""Session state behind a store interface (ADR-0009). In-memory now; Redis is the production backend."""

from __future__ import annotations

import uuid
from typing import Protocol

from pydantic import BaseModel

from servicing.runtime.messages import Message


class Session(BaseModel):
    id: str
    customer_id: str
    version: int = 0
    history: list[Message] = []


class VersionConflict(Exception):
    """Another writer saved this session since it was loaded."""


class SessionStore(Protocol):
    async def create(self, customer_id: str) -> Session: ...
    async def get(self, session_id: str) -> Session | None: ...
    async def save(self, session: Session) -> Session: ...


class InMemorySessionStore:
    """Copies on read and write, so callers can't rely on shared objects (as with a real external store)."""

    def __init__(self) -> None:
        self._data: dict[str, Session] = {}

    async def create(self, customer_id: str) -> Session:
        session = Session(id=uuid.uuid4().hex, customer_id=customer_id)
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
