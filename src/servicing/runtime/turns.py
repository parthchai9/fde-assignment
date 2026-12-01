"""One way to run a customer turn, shared by text and voice (ADR-0003, ADR-0009).

Each turn loads the session, runs the engine, and saves with a version check. Turns for one
session run one at a time. Every engine event is published to the session's subscribers
(the UI), so a voice turn shows transcripts and cards exactly like a text turn.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from servicing.gateway.core import CallContext
from servicing.runtime.engine import Engine, EngineEvent
from servicing.runtime.session import SessionStore, VersionConflict
from servicing.tools.base import ToolDeps

log = logging.getLogger("servicing.turns")

Channel = Literal["text", "voice"]


class SessionExpired(Exception):
    pass


class SessionEvents:
    """In-process fan-out of UI events per session. Production: Redis pub/sub or similar (ADR-0009)."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, session_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers[session_id].add(queue)
        return queue

    def unsubscribe(self, session_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers[session_id].discard(queue)
        if not self._subscribers[session_id]:
            del self._subscribers[session_id]

    def publish(self, session_id: str, event: dict[str, Any]) -> None:
        for queue in self._subscribers.get(session_id, ()):
            queue.put_nowait(event)


class TurnRunner:
    def __init__(
        self,
        store: SessionStore,
        engine: Engine,
        deps_for: Callable[[CallContext], ToolDeps],
        events: SessionEvents,
        budgets_s: dict[Channel, float] | None = None,
    ):
        self._store = store
        self._engine = engine
        self._deps_for = deps_for
        self._events = events
        # Time budget per turn: every backend call is capped by what's left (ADR-0006). Voice is
        # tighter because silence is worse on a call. Config, to be tuned with the bench.
        self._budgets_s = budgets_s or {"text": 10.0, "voice": 6.0}
        # Per-session lock: one turn at a time. In-process only; a shared lock is the
        # multi-instance version (ADR-0009). Entries are not yet expired with sessions.
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def run(self, session_id: str, text: str, channel: Channel) -> AsyncIterator[EngineEvent]:
        async with self._locks[session_id]:
            session = await self._store.get(session_id)
            if session is None:
                raise SessionExpired(session_id)
            turn_id = uuid.uuid4().hex[:12]
            start = time.perf_counter()
            self._events.publish(
                session_id, {"type": "turn_start", "turn_id": turn_id, "channel": channel, "user_text": text}
            )
            interrupted = False
            try:
                ctx = CallContext.with_budget(session.customer_id, self._budgets_s[channel])
                async for ev in self._engine.respond(session, text, self._deps_for(ctx)):
                    self._events.publish(session_id, ev.model_dump(mode="json"))
                    yield ev
            except asyncio.CancelledError:
                interrupted = True  # barge-in: the engine has already closed out the history
                raise
            finally:
                # Shielded: an interrupted turn must still be saved, so the next turn knows
                # what was said before the customer cut in.
                await asyncio.shield(self._save(session))
                ms = round((time.perf_counter() - start) * 1000, 1)
                self._events.publish(
                    session_id,
                    {
                        "type": "turn_end",
                        "turn_id": turn_id,
                        "channel": channel,
                        "ms": ms,
                        "interrupted": interrupted,
                    },
                )
                log.info("turn %s channel=%s ms=%.1f interrupted=%s", turn_id, channel, ms, interrupted)

    async def _save(self, session) -> None:
        try:
            await self._store.save(session)
        except VersionConflict:
            log.warning("session %s changed during a turn; turn not saved", session.id)
