"""One way to run a customer turn, shared by text and voice (ADR-0003, ADR-0009).

Each turn loads the session, runs the engine, and saves with a version check. Turns for one
session run one at a time. Every engine event is published to the session's subscribers
(the UI), so a voice turn shows transcripts and cards exactly like a text turn.

While an action awaits approval, a short yes or no (or a one-time code) is handled by the
action flow in code, not the model. Buttons in the UI arrive as "ui" turns through decide().

Each session has an active workflow pack; its engine and policy serve the turn. Switching
pack keeps the session's identity and history (ADR-0007).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, Literal

from opentelemetry import context as otel_context
from opentelemetry import trace

from servicing.gateway.core import CallContext
from servicing.runtime.actions import ActionFlow, Decision, Emit
from servicing.runtime.engine import Engine, EngineEvent, TextOut
from servicing.runtime.session import Session, SessionStore, VersionConflict
from servicing.telemetry import tracer
from servicing.tools.base import PackPolicy, ToolDeps

log = logging.getLogger("servicing.turns")

Channel = Literal["text", "voice", "ui"]  # ui: a button or code entered on a confirmation card
TurnBody = Callable[[Session, ToolDeps, Emit], AsyncIterator[EngineEvent]]


class SessionExpired(Exception):
    pass


class UnknownPack(Exception):
    """The pack doesn't exist, or isn't one of this customer's products."""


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
        engines: Mapping[str, Engine],  # one per workflow pack, by pack ID
        deps_for: Callable[[CallContext, PackPolicy], ToolDeps],
        events: SessionEvents,
        actions: ActionFlow,
        budgets_s: dict[Channel, float] | None = None,
    ):
        self._store = store
        self._engines = engines
        self._deps_for = deps_for
        self._events = events
        self._actions = actions
        # Time budget per turn: every backend call is capped by what's left (ADR-0006). Voice is
        # tighter because silence is worse on a call. Config, to be tuned with the bench.
        self._budgets_s = {"text": 10.0, "voice": 6.0, "ui": 10.0} | (budgets_s or {})
        # Per-session lock: one turn at a time. In-process only; a shared lock is the
        # multi-instance version (ADR-0009). Entries are not yet expired with sessions.
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def run(self, session_id: str, text: str, channel: Channel) -> AsyncIterator[EngineEvent]:
        """A customer turn, typed or spoken."""

        async def body(session: Session, deps: ToolDeps, emit: Emit) -> AsyncIterator[EngineEvent]:
            if session.pending_action is not None:
                reply = await self._actions.on_utterance(session, text, deps, emit)
                if reply is not None:
                    yield TextOut(text=reply)
                    return
            async for ev in self._engines[session.pack_id].respond(session, text, deps):
                yield ev

        async for ev in self._turn(session_id, text, channel, body):
            yield ev

    async def decide(
        self, session_id: str, proposal_id: str, decision: Decision, otp: str | None = None
    ) -> AsyncIterator[EngineEvent]:
        """A button press or code entered on a confirmation card."""
        shown = {"confirm": "Confirm", "cancel": "Cancel", "otp": "Entered the code"}[decision]

        async def body(session: Session, deps: ToolDeps, emit: Emit) -> AsyncIterator[EngineEvent]:
            yield TextOut(text=await self._actions.on_decision(session, proposal_id, decision, otp, deps, emit))

        async for ev in self._turn(session_id, shown, "ui", body):
            yield ev

    async def switch_pack(self, session_id: str, pack_id: str) -> None:
        """Change the session's active pack. A pending action belongs to the old pack's
        conversation, so it is cancelled (and audited) rather than carried across."""
        async with self._locks[session_id]:
            session = await self._store.get(session_id)
            if session is None:
                raise SessionExpired(session_id)
            if pack_id not in self._engines or pack_id not in session.pack_ids:
                raise UnknownPack(pack_id)
            if pack_id == session.pack_id:
                return

            def emit(event: dict[str, Any]) -> None:
                self._events.publish(session_id, event)

            self._actions.discard(session, "switched product", emit)
            session.pack_id = pack_id
            await self._save(session)
            self._events.publish(session_id, {"type": "pack_switched", "pack_id": pack_id})
            log.info("session %s switched to pack %s", session_id, pack_id)

    async def _turn(self, session_id: str, text: str, channel: Channel, body: TurnBody) -> AsyncIterator[EngineEvent]:
        async with self._locks[session_id]:
            session = await self._store.get(session_id)
            if session is None:
                raise SessionExpired(session_id)
            turn_id = uuid.uuid4().hex[:12]
            start = time.perf_counter()
            # One trace per turn (ADR-0010). The span is made current for the turn's body, so
            # model rounds, tools, backend calls and action steps nest under it.
            span = tracer.start_span(
                "turn",
                # A root span: a turn is its own trace, not part of the connection that carried it.
                context=otel_context.Context(),
                attributes={"turn.id": turn_id, "turn.channel": channel, "turn.pack": session.pack_id},
            )
            token = otel_context.attach(trace.set_span_in_context(span))
            trace_id = f"{span.get_span_context().trace_id:032x}"
            self._events.publish(
                session_id,
                {"type": "turn_start", "turn_id": turn_id, "trace_id": trace_id, "channel": channel, "user_text": text},
            )
            interrupted = False
            first_text_ms: float | None = None
            try:
                ctx = CallContext.with_budget(session.customer_id, self._budgets_s[channel])

                def emit(event: dict[str, Any]) -> None:
                    self._events.publish(session_id, event)

                deps = self._deps_for(ctx, self._engines[session.pack_id].pack.policy)
                async for ev in body(session, deps, emit):
                    if first_text_ms is None and isinstance(ev, TextOut):
                        # Time to the first sentence the customer sees (or, on voice, hears).
                        first_text_ms = (time.perf_counter() - start) * 1000
                        span.set_attribute("turn.first_text_ms", round(first_text_ms, 1))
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
                span.set_attribute("turn.interrupted", interrupted)
                self._events.publish(
                    session_id,
                    {
                        "type": "turn_end",
                        "turn_id": turn_id,
                        "trace_id": trace_id,
                        "channel": channel,
                        "ms": ms,
                        "interrupted": interrupted,
                    },
                )
                log.info("turn %s channel=%s ms=%.1f interrupted=%s", turn_id, channel, ms, interrupted)
                span.end()
                otel_context.detach(token)

    async def _save(self, session) -> None:
        try:
            await self._store.save(session)
        except VersionConflict:
            log.warning("session %s changed during a turn; turn not saved", session.id)
