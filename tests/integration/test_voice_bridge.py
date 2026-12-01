"""Voice bridge inside a real Pipecat pipeline (no audio, no keys): a transcribed user turn goes
through the shared TurnRunner and comes out as a filler plus streamed LLM text for TTS."""

from pipecat.frames.frames import LLMContextFrame, LLMFullResponseEndFrame, LLMTextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents
from servicing.voice.bridge import SESSION_EXPIRED, EngineLLMService, SpokenUiTurns
from servicing.voice.echo_guard import RecentBotSpeech
from tests.conftest import ALL_TOOLS, make_runner

FILLERS = {spec.name: spec.filler for spec in ALL_TOOLS if spec.filler}


def context_with(text: str) -> LLMContext:
    return LLMContext(messages=[{"role": "user", "content": text}])


async def test_voice_turn_speaks_filler_then_answer(backends):
    store, events = InMemorySessionStore(), SessionEvents()
    session = await store.create("C001")
    turns = make_runner(backends, store, events)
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


async def test_voice_turn_for_expired_session_says_so(backends):
    turns = make_runner(backends, InMemorySessionStore(), SessionEvents())

    down, _ = await run_test(
        EngineLLMService(turns, "gone", FILLERS, RecentBotSpeech()),
        frames_to_send=[LLMContextFrame(context=context_with("hello"))],
    )

    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == [SESSION_EXPIRED]


def test_ui_turn_replies_are_picked_out_for_speech():
    spoken = SpokenUiTurns()
    events = [
        {"type": "turn_start", "channel": "text", "user_text": "hi"},
        {"type": "text", "text": "typed turns reach TTS through the bridge"},
        {"type": "turn_end", "channel": "text"},
        {"type": "turn_start", "channel": "ui", "user_text": "Confirm"},
        {"type": "action_update", "stage": "done"},
        {"type": "text", "text": "Done. I've raised dispute SR-10001."},
        {"type": "turn_end", "channel": "ui"},
    ]
    assert [t for t in map(spoken.feed, events) if t] == ["Done. I've raised dispute SR-10001."]
