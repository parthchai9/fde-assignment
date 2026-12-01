"""Voice bridge inside a real Pipecat pipeline (no audio, no keys): a transcribed user turn goes
through the shared TurnRunner and comes out as a filler plus streamed LLM text for TTS."""

from pipecat.frames.frames import LLMContextFrame, LLMFullResponseEndFrame, LLMTextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.tools.base import ToolDeps, ToolRegistry
from servicing.tools.loans import LOAN_TOOLS
from servicing.voice.bridge import SESSION_EXPIRED, EngineLLMService
from servicing.voice.echo_guard import RecentBotSpeech

FILLERS = {spec.name: spec.filler for spec in LOAN_TOOLS if spec.filler}


def context_with(text: str) -> LLMContext:
    return LLMContext(messages=[{"role": "user", "content": text}])


async def test_voice_turn_speaks_filler_then_answer(loans):
    store, events = InMemorySessionStore(), SessionEvents()
    session = await store.create("C001")
    engine = Engine(ScriptedLLM(ttft_s=0), ToolRegistry(LOAN_TOOLS))
    turns = TurnRunner(store, engine, lambda cid: ToolDeps(customer_id=cid, loans=loans), events)
    recent = RecentBotSpeech()

    down, _ = await run_test(
        EngineLLMService(turns, session.id, FILLERS, recent),
        frames_to_send=[LLMContextFrame(context=context_with("Why did my EMI go up?"))],
    )

    speak = [f for f in down if isinstance(f, TTSSpeakFrame)]
    assert [f.text for f in speak] == ["Let me check your rate history."]
    spoken = "".join(f.text for f in down if isinstance(f, LLMTextFrame))
    assert "floating rate was reset" in spoken
    assert isinstance([f for f in down if not isinstance(f, LLMTextFrame)][-1], LLMFullResponseEndFrame)
    # What the bot said is remembered (in spoken form) for echo suppression.
    assert "25 thousand 575 rupees" in " ".join(recent.words())
    assert (await store.get(session.id)).version == 1


async def test_voice_turn_for_expired_session_says_so(loans):
    engine = Engine(ScriptedLLM(ttft_s=0), ToolRegistry(LOAN_TOOLS))
    turns = TurnRunner(
        InMemorySessionStore(), engine, lambda cid: ToolDeps(customer_id=cid, loans=loans), SessionEvents()
    )

    down, _ = await run_test(
        EngineLLMService(turns, "gone", FILLERS, RecentBotSpeech()),
        frames_to_send=[LLMContextFrame(context=context_with("hello"))],
    )

    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == [SESSION_EXPIRED]
