"""The grounding check inside the engine: a model that invents a figure doesn't get it to the
customer, on screen or in speech, and the conversation history keeps only what was said."""

import asyncio
from collections.abc import Sequence

from servicing.runtime.engine import MODEL_DOWN, UNGROUNDED, Engine, GroundingViolation, TextOut
from servicing.runtime.llm import TextDelta, ToolCallsRequested
from servicing.runtime.messages import AssistantMsg, ToolCall, ToolResultMsg
from servicing.runtime.session import Session
from tests.conftest import PACKS


class LyingLLM:
    """Calls get_loan_summary, then answers with the real EMI and an invented saving."""

    label = "fake"

    def __init__(self, answer: str):
        self.answer = answer

    async def stream(self, system: str, history: Sequence, tools: Sequence):
        if not any(isinstance(m, ToolResultMsg) for m in history):
            yield ToolCallsRequested([ToolCall(id="c1", name="get_loan_summary", args={})])
            return
        for word in self.answer.split(" "):
            yield TextDelta(word + " ")


async def run(answer: str, backends) -> tuple[list, Session]:
    session = Session(id="g", customer_id="C001", pack_id="loans", pack_ids=["loans"])
    engine = Engine(LyingLLM(answer), PACKS["loans"])
    events = [ev async for ev in engine.respond(session, "What's my EMI?", backends.deps())]
    return events, session


async def test_a_sentence_with_an_invented_figure_is_dropped(backends):
    events, session = await run("Your EMI is ₹25,575. Prepaying would save you ₹9,99,999.", backends)
    said = "".join(e.text for e in events if isinstance(e, TextOut))
    assert said.strip() == "Your EMI is ₹25,575."
    [violation] = [e for e in events if isinstance(e, GroundingViolation)]
    assert violation.figures == ["999999"]
    assert session.history[-1] == AssistantMsg(text=said)  # history holds what the customer got


async def test_if_nothing_survives_the_customer_is_pointed_to_the_cards(backends):
    events, session = await run("You'd save ₹9,99,999.", backends)
    assert [e.text for e in events if isinstance(e, TextOut)] == [UNGROUNDED]
    assert session.history[-1].text == UNGROUNDED


class FailingLLM:
    label = "fake"

    async def stream(self, system: str, history: Sequence, tools: Sequence):
        yield TextDelta("Let me check that. ")
        raise RuntimeError("429 RESOURCE_EXHAUSTED")


async def test_a_model_failure_ends_the_turn_politely(backends):
    session = Session(id="f", customer_id="C001", pack_id="loans", pack_ids=["loans"])
    events = [ev async for ev in Engine(FailingLLM(), PACKS["loans"]).respond(session, "hi", backends.deps())]
    said = "".join(e.text for e in events if isinstance(e, TextOut))
    assert said == "Let me check that. " + MODEL_DOWN
    assert session.history[-1] == AssistantMsg(text=said)


class HungLLM:
    label = "fake"

    async def stream(self, system: str, history: Sequence, tools: Sequence):
        await asyncio.sleep(60)
        yield TextDelta("never")


async def test_a_hung_model_is_cut_off(backends):
    session = Session(id="h", customer_id="C001", pack_id="loans", pack_ids=["loans"])
    engine = Engine(HungLLM(), PACKS["loans"], stall_timeout_s=0.05)
    events = [ev async for ev in engine.respond(session, "hi", backends.deps())]
    assert [e.text for e in events if isinstance(e, TextOut)] == [MODEL_DOWN]
