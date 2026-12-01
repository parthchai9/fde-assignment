"""SPIKE (throwaway): Pipecat voice bot with our engine as the LLM step (ADR-0003 gate).

Run:  uv run bot.py   then open http://localhost:7860/client/
Every turn's timings are appended to results/turns.jsonl.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameDirection
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.services.llm_service import LLMService
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.workers.runner import WorkerRunner

load_dotenv(override=True)

from echo_guard import EchoAwareUserTurnStartStrategy, RecentBotSpeech  # noqa: E402
from engine import Filler, Text, ToolTiming  # noqa: E402
from pipecat.turns.user_turn_strategies import UserTurnStrategies, default_user_turn_stop_strategies  # noqa: E402
from scripted_engine import make_engine  # noqa: E402

ENGINE, ENGINE_LABEL = make_engine()
RESULTS = Path(__file__).parent / "results" / "turns.jsonl"
RESULTS.parent.mkdir(exist_ok=True)


def record(kind: str, **data) -> None:
    with RESULTS.open("a") as f:
        f.write(json.dumps({"ts": time.time(), "kind": kind, "llm": ENGINE_LABEL, **data}) + "\n")


def last_user_text(context: LLMContext) -> str:
    for m in reversed(context.get_messages()):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            return c if isinstance(c, str) else " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return ""


class EngineLLMService(LLMService):
    """Thin adapter: Pipecat owns turns and audio, our engine owns reasoning and tools.

    Pipecat cancels this processor's task on interruption, which raises
    CancelledError inside Engine.respond — that is the barge-in cancellation path.
    """

    def __init__(self, engine, recent: RecentBotSpeech, **kwargs):
        super().__init__(**kwargs)
        self._engine = engine
        self._recent = recent

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            await self._respond(frame.context)
        else:
            await self.push_frame(frame, direction)

    async def _respond(self, context: LLMContext):
        text = last_user_text(context)
        logger.info(f"user: {text!r}")
        await self.push_frame(LLMFullResponseStartFrame())
        await self.start_processing_metrics()
        await self.start_ttfb_metrics()
        first = True
        try:
            async for ev in self._engine.respond(text):
                if isinstance(ev, Text):
                    if first:
                        await self.stop_ttfb_metrics()
                        first = False
                    self._recent.add(ev.delta)
                    await self._push_llm_text(ev.delta)
                elif isinstance(ev, Filler):
                    # Spoken immediately, independent of sentence aggregation.
                    self._recent.add(ev.text)
                    await self.push_frame(TTSSpeakFrame(ev.text))
                    record("filler", text=ev.text)
                elif isinstance(ev, ToolTiming):
                    record("tool", name=ev.name, seconds=round(ev.seconds, 3))
        finally:
            await self.stop_processing_metrics()
            await self.push_frame(LLMFullResponseEndFrame())


class BargeInObserver(BaseObserver):
    """Time from user starting to speak (while bot is speaking) to bot audio stopping."""

    def __init__(self):
        super().__init__()
        self._bot_speaking = False
        self._barge_at: float | None = None
        self._seen: set[int] = set()

    async def on_push_frame(self, data: FramePushed):
        f = data.frame
        if f.id in self._seen:
            return
        if isinstance(f, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, UserStartedSpeakingFrame)):
            self._seen.add(f.id)
        if isinstance(f, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(f, UserStartedSpeakingFrame) and self._bot_speaking:
            self._barge_at = time.perf_counter()
        elif isinstance(f, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            if self._barge_at is not None:
                ms = (time.perf_counter() - self._barge_at) * 1000
                record("barge_in", stop_ms=round(ms))
                logger.info(f"barge-in: bot audio stopped {ms:.0f} ms after user started speaking")
                self._barge_at = None


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments):
    stt = DeepgramSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
    tts = DeepgramTTSService(api_key=os.environ["DEEPGRAM_API_KEY"])
    logger.info(f"LLM stage: {ENGINE_LABEL}")
    recent = RecentBotSpeech()
    llm = EngineLLMService(ENGINE, recent)

    # Replaces Pipecat's default start strategies (any VAD activity interrupts),
    # which let speaker echo make the bot interrupt itself. See echo_guard.py.
    start = EchoAwareUserTurnStartStrategy(
        recent, min_words=int(os.getenv("SPIKE_MIN_WORDS", "2")),
        on_suppressed=lambda text, score: record("echo_suppressed", text=text, score=round(score, 2)),
    )
    context = LLMContext()
    user_agg, assistant_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_strategies=UserTurnStrategies(start=[start], stop=default_user_turn_stop_strategies()),
        ),
    )
    pipeline = Pipeline([transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg])

    latency = UserBotLatencyObserver()

    @latency.event_handler("on_latency_measured")
    async def _measured(_obs, seconds):
        record("turn", user_stop_to_bot_speech_ms=round(seconds * 1000))

    @latency.event_handler("on_latency_breakdown")
    async def _breakdown(_obs, breakdown):
        lines = list(breakdown.turn_contribution_lines())
        for line in lines:
            logger.info(line)
        record("breakdown", lines=lines)

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[latency, BargeInObserver()],
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def _connected(_t, _c):
        logger.info("client connected")
        greeting = "Hi, this is your loan assistant. How can I help?"
        recent.add(greeting)
        await worker.queue_frames([TTSSpeakFrame(greeting)])

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_t, _c):
        await runner.cancel()

    await runner.run()


async def bot(runner_args: RunnerArguments):
    transport = await create_transport(
        runner_args, {"webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True)}
    )
    await run_bot(transport, runner_args)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
