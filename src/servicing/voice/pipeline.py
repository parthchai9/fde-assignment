"""One voice session: browser WebRTC -> Deepgram STT -> our engine -> Deepgram TTS -> browser.

Pipeline shape and turn-taking settings come from the voice spike (ADR-0003), with the echo
guard and a shorter end-of-turn fallback.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import TTSSpeakFrame
from pipecat.observers.speaking_observer import SpeakingObserver
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.settings import Settings
from servicing.voice.bridge import EngineLLMService, SpokenUiTurns
from servicing.voice.echo_guard import EchoAwareUserTurnStartStrategy, RecentBotSpeech
from servicing.voice.speech_text import speech_transform, to_speech

log = logging.getLogger("servicing.voice")

GREETING = "Hi, I'm listening. How can I help with your loan?"


async def run_voice_session(
    connection: SmallWebRTCConnection,
    *,
    session_id: str,
    turns: TurnRunner,
    fillers: dict[str, str],
    settings: Settings,
    events: SessionEvents,
) -> None:
    def publish(event: dict) -> None:
        events.publish(session_id, event)

    key = settings.deepgram_api_key.get_secret_value() if settings.deepgram_api_key else ""
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    stt = DeepgramSTTService(api_key=key)
    tts = DeepgramTTSService(api_key=key, text_transforms=[("*", speech_transform)])
    recent = RecentBotSpeech()
    llm = EngineLLMService(turns, session_id, fillers, recent)

    start = EchoAwareUserTurnStartStrategy(
        recent,
        min_words=settings.voice_min_words,
        on_suppressed=lambda text, score: publish(
            {"type": "voice_echo_suppressed", "text": text, "score": round(score, 2)}
        ),
    )
    stop = TurnAnalyzerUserTurnStopStrategy(
        turn_analyzer=LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.voice_turn_fallback_s))
    )
    user_agg, assistant_agg = LLMContextAggregatorPair(
        LLMContext(),
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_strategies=UserTurnStrategies(start=[start], stop=[stop]),
        ),
    )
    pipeline = Pipeline([transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg])

    latency = UserBotLatencyObserver()

    @latency.event_handler("on_latency_breakdown")
    async def _breakdown(_observer, breakdown):
        # Per-stage voice timings; these join the OpenTelemetry trace in the observability phase.
        lines = [line.strip() for line in breakdown.turn_contribution_lines()]
        log.info("voice latency: %s", " | ".join(lines))
        publish({"type": "voice_latency", "lines": lines})

    speaking = SpeakingObserver()

    @speaking.event_handler("on_speech_event")
    async def _speech(_observer, event):
        # Who has the floor right now, so the UI can show listening / hearing you / speaking.
        publish({"type": "voice_speech", "kind": str(event.kind)})

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[latency, speaking],
        # The UI gets transcripts and cards over the chat WebSocket, so Pipecat's RTVI client
        # protocol (which needs a WebRTC data channel) is off.
        enable_rtvi=False,
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    # Replies to buttons and codes entered in the app ("ui" turns) are spoken too, so a customer
    # on a voice call hears "Done, dispute SR-10001 is raised" after tapping Confirm.
    session_events = events.subscribe(session_id)

    async def speak_ui_turns() -> None:
        spoken = SpokenUiTurns()
        while True:
            text = spoken.feed(await session_events.get())
            if text:
                recent.add(to_speech(text))
                await worker.queue_frames([TTSSpeakFrame(text)])

    speaker: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def _connected(_transport, _client):
        nonlocal speaker
        log.info("voice connected: session %s", session_id)
        publish({"type": "voice_state", "state": "connected"})
        recent.add(GREETING)
        await worker.queue_frames([TTSSpeakFrame(GREETING)])
        speaker = asyncio.create_task(speak_ui_turns())

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_transport, _client):
        log.info("voice disconnected: session %s", session_id)
        publish({"type": "voice_state", "state": "disconnected"})
        await runner.cancel()

    try:
        await runner.run()
    finally:
        if speaker is not None:
            speaker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await speaker
        events.unsubscribe(session_id, session_events)
