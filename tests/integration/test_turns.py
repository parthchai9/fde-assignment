"""TurnRunner: shared by text and voice. Events reach subscribers; barge-in leaves a valid, saved history."""

import asyncio

import httpx
import pytest

from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.core import Gateway
from servicing.mocks import loans as loans_mock
from servicing.runtime.engine import INTERRUPTED, Engine, ToolStarted
from servicing.runtime.messages import AssistantMsg, ToolResultMsg, UserMsg
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, SessionExpired, TurnRunner
from servicing.tools.base import ToolDeps, ToolRegistry, ToolStatus
from servicing.tools.loans import LOAN_TOOLS


def make_runner(loans: LoansAdapter, store: InMemorySessionStore, events: SessionEvents) -> TurnRunner:
    engine = Engine(ScriptedLLM(ttft_s=0), ToolRegistry(LOAN_TOOLS))
    return TurnRunner(store, engine, lambda cid: ToolDeps(customer_id=cid, loans=loans), events)


def drain(queue: asyncio.Queue) -> list[dict]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


async def test_turn_publishes_events_and_saves(loans):
    store, events = InMemorySessionStore(), SessionEvents()
    session = await store.create("C001")
    queue = events.subscribe(session.id)

    async for _ in make_runner(loans, store, events).run(session.id, "When is my next EMI due?", "voice"):
        pass

    published = drain(queue)
    assert [e["type"] for e in (published[0], published[-1])] == ["turn_start", "turn_end"]
    assert published[0]["channel"] == "voice" and published[0]["user_text"] == "When is my next EMI due?"
    assert any(e["type"] == "tool_finished" and e["name"] == "get_loan_summary" for e in published)
    saved = await store.get(session.id)
    assert saved.version == 1 and isinstance(saved.history[0], UserMsg)


async def test_unknown_session_raises():
    runner = make_runner(None, InMemorySessionStore(), SessionEvents())
    with pytest.raises(SessionExpired):
        async for _ in runner.run("missing", "hi", "text"):
            pass


async def test_barge_in_during_slow_tool_keeps_history_valid_and_saved():
    """Cancel mid-tool (what Pipecat does on barge-in): every tool call still gets a result."""
    slow = httpx.ASGITransport(app=loans_mock.create_app(latency_scale=1.0))  # rate history takes 0.6 s
    async with httpx.AsyncClient(transport=slow, base_url="http://loans") as client:
        loans = LoansAdapter(Gateway({"loans": client}, timeout_s=5.0))
        store, events = InMemorySessionStore(), SessionEvents()
        session = await store.create("C001")
        queue = events.subscribe(session.id)
        runner = make_runner(loans, store, events)
        tool_started = asyncio.Event()

        async def voice_turn():
            async for ev in runner.run(session.id, "Why did my EMI go up?", "voice"):
                if isinstance(ev, ToolStarted):
                    tool_started.set()

        task = asyncio.create_task(voice_turn())
        await tool_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        saved = await store.get(session.id)
        tool_msgs = [m for m in saved.history if isinstance(m, ToolResultMsg)]
        assert tool_msgs and all(m.result.status is ToolStatus.UNAVAILABLE for m in tool_msgs)
        assert isinstance(saved.history[-1], AssistantMsg) and saved.history[-1].text == INTERRUPTED.strip()
        last = drain(queue)[-1]
        assert last["type"] == "turn_end" and last["interrupted"] is True

        # The next turn (change of intent) runs normally on the saved history.
        async for _ in runner.run(session.id, "When is my next EMI due?", "voice"):
            pass
        assert (await store.get(session.id)).version == 2
