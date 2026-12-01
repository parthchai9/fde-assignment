"""Pipecat's LLM step, replaced by our engine (ADR-0003).

Pipecat owns audio, turn-taking and barge-in; the shared TurnRunner owns reasoning, tools
and session state, so voice and text behave identically. On barge-in Pipecat cancels this
processor's task, which raises CancelledError inside the turn: the engine closes out the
history and the runner saves it.
"""

from __future__ import annotations

import logging

from pipecat.frames.frames import (
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings

from servicing.runtime.engine import TextOut, ToolStarted
from servicing.runtime.turns import SessionExpired, TurnRunner
from servicing.voice.echo_guard import RecentBotSpeech
from servicing.voice.speech_text import to_speech

log = logging.getLogger("servicing.voice")

SESSION_EXPIRED = "Your session has expired. Please sign in again."


def last_user_text(context: LLMContext) -> str:
    for message in reversed(context.get_messages()):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            return " ".join(p.get("text", "") for p in content or [] if isinstance(p, dict))
    return ""


class EngineLLMService(LLMService):
    def __init__(
        self,
        turns: TurnRunner,
        session_id: str,
        fillers: dict[str, str],
        recent: RecentBotSpeech,
        **kwargs,
    ):
        # Sampling settings belong to the engine's model, not to Pipecat; declare them unsupported.
        unsupported = LLMSettings(
            model=None,
            system_instruction=None,
            temperature=None,
            max_tokens=None,
            top_p=None,
            top_k=None,
            frequency_penalty=None,
            presence_penalty=None,
            seed=None,
            filter_incomplete_user_turns=None,
            user_turn_completion_config=None,
        )
        super().__init__(settings=unsupported, **kwargs)
        self._turns = turns
        self._session_id = session_id
        self._fillers = fillers
        self._recent = recent

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            await self._respond(frame.context)
        else:
            await self.push_frame(frame, direction)

    async def _respond(self, context: LLMContext) -> None:
        text = last_user_text(context).strip()
        if not text:
            return
        await self.push_frame(LLMFullResponseStartFrame())
        await self.start_processing_metrics()
        await self.start_ttfb_metrics()
        spoken = False
        try:
            async for ev in self._turns.run(self._session_id, text, "voice"):
                if isinstance(ev, TextOut):
                    if not spoken:
                        await self.stop_ttfb_metrics()
                        spoken = True
                    self._recent.add(to_speech(ev.text))
                    await self._push_llm_text(ev.text)
                elif isinstance(ev, ToolStarted) and not spoken and ev.name in self._fillers:
                    # Fill the silence before a slow tool; spoken at once, outside sentence aggregation.
                    filler = self._fillers[ev.name]
                    self._recent.add(filler)
                    await self.push_frame(TTSSpeakFrame(filler))
                    spoken = True
        except SessionExpired:
            log.warning("voice turn for expired session %s", self._session_id)
            self._recent.add(SESSION_EXPIRED)
            await self.push_frame(TTSSpeakFrame(SESSION_EXPIRED))
        finally:
            await self.stop_processing_metrics()
            await self.push_frame(LLMFullResponseEndFrame())


class SpokenUiTurns:
    """Picks out the reply to each "ui" turn (a button or code entered in the app) from a session's
    events, so a live voice call can speak it. Typed and spoken turns already reach TTS another way."""

    def __init__(self) -> None:
        self._parts: list[str] | None = None

    def feed(self, event: dict) -> str | None:
        """Returns the text to speak when a ui turn ends, otherwise None."""
        kind = event.get("type")
        if kind == "turn_start":
            self._parts = [] if event.get("channel") == "ui" else None
        elif kind == "text" and self._parts is not None:
            self._parts.append(event["text"])
        elif kind == "turn_end" and self._parts is not None:
            text, self._parts = "".join(self._parts).strip(), None
            return text or None
        return None
