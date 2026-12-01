"""Query engine: model-driven tool loop over deterministic, sourced tools (ADR-0005).

The model chooses tools and explains results; tools fetch and compute. Independent tool calls
in one step run in parallel. The model's text is released a sentence at a time, and only if
every figure in the sentence came from a tool (the number-grounding check). When a tool
proposes an action, the runtime holds it for approval and asks the templated confirmation
question itself, ending the turn: the model never words what the customer agrees to (ADR-0008).

One engine serves one workflow pack: the pack supplies the tools and instructions (ADR-0007).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Literal

from opentelemetry.trace import StatusCode
from pydantic import BaseModel, ValidationError

from servicing.gateway.core import BackendError
from servicing.packs.model import Pack
from servicing.runtime.grounding import Grounding, SentenceBuffer
from servicing.runtime.llm import LLM, LLMEvent, TextDelta
from servicing.runtime.messages import AssistantMsg, ToolCall, ToolResultMsg, UserMsg
from servicing.runtime.session import Session
from servicing.telemetry import tracer
from servicing.tools.base import Card, Proposal, Source, ToolDeps, ToolResult, ToolStatus

if TYPE_CHECKING:
    from servicing.runtime.actions import ActionFlow

log = logging.getLogger("servicing.engine")

SYSTEM_PROMPT = """You are a servicing assistant for a lending company, talking to an authenticated \
customer about their own accounts. Use tools for every figure: never calculate or estimate numbers \
yourself, and only state numbers that tools returned, written as digits. Write rupee amounts rounded \
to the rupee with Indian grouping, like ₹25,575 or ₹24,85,000, and dates like 5 December 2026. If a \
tool is unavailable, say what you couldn't check. If a tool result has notes (something not checked, \
or policy taken from a saved copy), say so in one short sentence, without the time. Keep answers \
short and plain: a few sentences of plain text, no markdown, lists or headings, because replies are \
also spoken. To take an action, call its propose_ tool: the customer then confirms it, so never say \
an action is done unless the conversation shows it was."""


class TextOut(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ToolStarted(BaseModel):
    type: Literal["tool_started"] = "tool_started"
    call_id: str
    name: str
    filler: str | None = None  # the pack's phrase to say while this tool runs, on voice


class GroundingViolation(BaseModel):
    """A sentence dropped because a figure in it came from no tool (ADR-0005)."""

    type: Literal["grounding_violation"] = "grounding_violation"
    sentence: str
    figures: list[str]


class ProposalView(BaseModel):
    """What the UI needs to render approval controls on a confirmation card."""

    id: str
    requires_otp: bool
    otp_to: str | None = None


class ToolFinished(BaseModel):
    type: Literal["tool_finished"] = "tool_finished"
    call_id: str
    name: str
    status: ToolStatus
    ms: float
    card: Card | None = None
    sources: list[Source] = []
    error: str | None = None
    notes: list[str] = []
    proposal: ProposalView | None = None


EngineEvent = TextOut | ToolStarted | ToolFinished | GroundingViolation

GIVE_UP = "Sorry, I couldn't complete that. Could you rephrase the question?"
# Said when the model itself fails (rate limit, outage): tools and data are fine, the model isn't.
MODEL_DOWN = "Sorry, I can't answer right now. Please try again in a moment."
# Said when every sentence of a reply was dropped by the grounding check.
UNGROUNDED = "Sorry, I couldn't state that reliably. The figures from your account are on the cards above."
INTERRUPTED = " [interrupted by the customer]"


class Engine:
    def __init__(
        self,
        llm: LLM,
        pack: Pack,
        *,
        actions: ActionFlow | None = None,
        max_rounds: int = 4,
        stall_timeout_s: float = 12.0,
    ):
        self._llm = llm
        self._stall_timeout_s = stall_timeout_s
        self.pack = pack
        self._registry = pack.registry
        self._system = f"{SYSTEM_PROMPT}\n\n{pack.config.instructions}"
        self._actions = actions
        self._max_rounds = max_rounds

    async def respond(self, session: Session, user_text: str, deps: ToolDeps) -> AsyncIterator[EngineEvent]:
        """Run one customer turn, appending to session.history as it goes."""
        session.history.append(UserMsg(text=user_text))
        tools = self._registry.specs()
        dropped = False  # a sentence failed the grounding check this turn
        said = False

        for round_no in range(1, self._max_rounds + 1):
            text: list[str] = []  # what reached the customer: grounded sentences only
            calls: list[ToolCall] = []
            # Not made current: it spans yields to the caller. Tools are the turn's children.
            span = tracer.start_span("llm", attributes={"llm.model": self._llm.label, "llm.round": round_no})
            start = time.perf_counter()
            first: float | None = None
            check_s, checked, dropped_here = 0.0, 0, 0
            grounding = Grounding.from_history(session.history)
            sentences = SentenceBuffer()

            try:
                async for ev in _stall_guard(
                    self._llm.stream(self._system, session.history, tools), self._stall_timeout_s
                ):
                    if first is None:
                        first = time.perf_counter()
                        span.set_attribute("llm.ttft_ms", round((first - start) * 1000, 1))
                    if isinstance(ev, TextDelta):
                        pieces = sentences.feed(ev.text)
                    else:
                        calls, pieces = ev.calls, []
                    t0 = time.perf_counter()
                    outs = self._check_all(pieces, grounding, session)
                    check_s += time.perf_counter() - t0
                    for out in outs:
                        checked += 1
                        if isinstance(out, TextOut):
                            text.append(out.text)
                        else:
                            dropped, dropped_here = True, dropped_here + 1
                        yield out
                t0 = time.perf_counter()
                outs = self._check_all([sentences.flush()], grounding, session)
                check_s += time.perf_counter() - t0
                for out in outs:
                    checked += 1
                    if isinstance(out, TextOut):
                        text.append(out.text)
                    else:
                        dropped, dropped_here = True, dropped_here + 1
                    yield out
            except asyncio.CancelledError:
                # Barge-in while speaking: keep what was said, marked, so the next turn has context.
                session.history.append(AssistantMsg(text="".join(text) + INTERRUPTED))
                span.set_attribute("llm.cancelled", True)
                raise
            except Exception as exc:
                # The model failed (rate limit, outage, bad response). Say so plainly; the turn ends
                # without tool calls, so the history stays valid for the next turn.
                log.warning("llm %s failed in session %s: %s", self._llm.label, session.id, exc)
                span.set_attribute("llm.error", type(exc).__name__)
                span.set_status(StatusCode.ERROR, str(exc)[:200])
                said_text = "".join(text)
                session.history.append(AssistantMsg(text=said_text + (" " if said_text else "") + MODEL_DOWN))
                yield TextOut(text=(" " if said_text else "") + MODEL_DOWN)
                return
            finally:
                span.set_attributes(
                    {
                        "llm.tool_calls": len(calls),
                        "grounding.sentences": checked,
                        "grounding.dropped": dropped_here,
                        "grounding.check_ms": round(check_s * 1000, 3),
                    }
                )
                span.end()
            said = said or bool("".join(text).strip())
            session.history.append(AssistantMsg(text="".join(text), tool_calls=calls))
            if not calls:
                if dropped and not said:
                    session.history.append(AssistantMsg(text=UNGROUNDED))
                    yield TextOut(text=UNGROUNDED)
                return

            for call in calls:
                yield ToolStarted(call_id=call.id, name=call.name, filler=self.pack.config.fillers.get(call.name))
            try:
                outcomes = await asyncio.gather(*(self._run_tool(call, deps) for call in calls))
            except asyncio.CancelledError:
                # Barge-in while tools run: every tool call needs a result for the history to
                # stay valid for the model. Reads are cancelled; actions are never cancelled
                # once dispatched (ADR-0003), which the action flow will enforce.
                for call in calls:
                    session.history.append(
                        ToolResultMsg(
                            call_id=call.id,
                            name=call.name,
                            args=call.args,
                            result=ToolResult(status=ToolStatus.UNAVAILABLE, error="cancelled: customer interrupted"),
                        )
                    )
                session.history.append(AssistantMsg(text=INTERRUPTED.strip()))
                raise
            prompt = None
            for call, (result, ms) in zip(calls, outcomes, strict=True):
                session.history.append(ToolResultMsg(call_id=call.id, name=call.name, args=call.args, result=result))
                view = None
                if result.proposal is not None:
                    if self._actions is None:
                        raise RuntimeError(f"tool {call.name} proposed an action but no action flow is configured")
                    self._check_allowed(result.proposal)
                    pending = self._actions.propose(session, result.proposal)
                    view = ProposalView(
                        id=pending.id, requires_otp=result.proposal.requires_otp, otp_to=result.proposal.otp_to
                    )
                    prompt = result.proposal.prompt
                yield ToolFinished(
                    call_id=call.id,
                    name=call.name,
                    status=result.status,
                    ms=round(ms, 1),
                    card=result.card,
                    sources=result.sources,
                    error=result.error,
                    notes=result.notes,
                    proposal=view,
                )
            if prompt is not None:
                # The confirmation question comes from the proposal's template, not the model.
                session.history.append(AssistantMsg(text=prompt))
                yield TextOut(text=prompt)
                return

        log.warning("max tool rounds (%d) reached in session %s", self._max_rounds, session.id)
        session.history.append(AssistantMsg(text=GIVE_UP))
        yield TextOut(text=GIVE_UP)

    @staticmethod
    def _check_all(sentences: list[str], grounding: Grounding, session: Session) -> list[TextOut | GroundingViolation]:
        """Each sentence passes as text, or is replaced by a report of the figures no tool returned."""
        out: list[TextOut | GroundingViolation] = []
        for sentence in (s for s in sentences if s.strip()):
            bad = grounding.unsupported(sentence)
            if not bad:
                out.append(TextOut(text=sentence))
                continue
            log.warning("grounding violation in session %s: %s in %r", session.id, bad, sentence.strip())
            out.append(GroundingViolation(sentence=sentence.strip(), figures=bad))
        return out

    def _check_allowed(self, proposal: Proposal) -> None:
        """The pack, not the tool, decides which actions exist here and which need a code."""
        policy = self.pack.policy
        if proposal.action not in self.pack.config.actions:
            raise RuntimeError(f"action {proposal.action!r} is not allowed in pack {self.pack.id!r}")
        if proposal.requires_otp != policy.requires_otp(proposal.action):
            raise RuntimeError(f"action {proposal.action!r} must follow pack {self.pack.id!r}'s one-time-code setting")

    async def _run_tool(self, call: ToolCall, deps: ToolDeps) -> tuple[ToolResult, float]:
        with tracer.start_as_current_span("tool", attributes={"tool.name": call.name}) as span:
            start = time.perf_counter()
            result = await self._execute(call, deps)
            span.set_attribute("tool.status", str(result.status))
            span.set_attribute("tool.partial", bool(result.notes))
            return result, (time.perf_counter() - start) * 1000

    async def _execute(self, call: ToolCall, deps: ToolDeps) -> ToolResult:
        spec = self._registry.get(call.name)
        if spec is None:
            return ToolResult(status=ToolStatus.UNAVAILABLE, error=f"unknown tool {call.name!r}")
        try:
            args = spec.args_model.model_validate(call.args)
        except ValidationError as exc:
            return ToolResult(status=ToolStatus.UNAVAILABLE, error=f"invalid arguments: {exc.errors()[0]['msg']}")
        try:
            return await spec.fn(args, deps)
        except BackendError as exc:
            log.warning("tool %s: backend %s failed: %s", call.name, exc.system, exc.reason)
            return ToolResult(status=ToolStatus.UNAVAILABLE, error=f"{exc.system} unavailable: {exc.reason}")
        except Exception:
            log.exception("tool %s raised", call.name)
            return ToolResult(status=ToolStatus.UNAVAILABLE, error="internal error")


class ModelStalled(Exception):
    """The model sent nothing for too long: treated like any other model failure."""


async def _stall_guard(stream: AsyncIterator[LLMEvent], timeout_s: float) -> AsyncIterator[LLMEvent]:
    """Bound the wait for each event from the model (the first token, and every gap after it),
    so a hung provider ends the turn with a reply instead of silence. Each wait is bounded
    separately, never across a yield, so the consumer's own time doesn't count."""
    it = aiter(stream)
    while True:
        try:
            ev = await asyncio.wait_for(anext(it), timeout_s)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise ModelStalled(f"no response from the model for {timeout_s:.0f}s") from None
        yield ev
