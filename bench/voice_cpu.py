"""CPU cost of one voice session's local audio work (ADR-0009), measured offline.

Per call, the app runs two models on the CPU: Silero voice-activity detection on every 20 ms of
caller audio, and the Smart Turn end-of-turn model at each pause. Speech-to-text and
text-to-speech run at the provider, so their local cost is network I/O only (not measured here).

Feeds synthesized speech with pauses through both models, outside any pipeline, and measures
process CPU time (all threads). Reports VAD CPU per second of audio, end-of-turn CPU per check,
and, derived from those, CPU per second of a call at the measured pause rate.

Usage: uv run --env-file .env python bench/voice_cpu.py   (needs DEEPGRAM_API_KEY to synthesize the speech)
"""

from __future__ import annotations

import time

import numpy as np
from harness import metadata, percentiles, save
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADState
from voice_check import RATE, SCRIPTS, synth

FRAME = 320  # 20 ms at 16 kHz


def audio() -> tuple[np.ndarray, list[np.ndarray]]:
    """Every scripted utterance with 1.5 s pauses, and the utterances on their own."""
    utterances = [synth(text) for script in SCRIPTS.values() for text, _ in script]
    pause = np.zeros(int(RATE * 1.5), dtype=np.int16)
    return np.concatenate([x for u in utterances for x in (u, pause)]), utterances


def main() -> None:
    pcm, utterances = audio()
    seconds = len(pcm) / RATE

    vad = SileroVADAnalyzer(sample_rate=RATE)
    vad.set_sample_rate(RATE)
    frames = [pcm[i : i + FRAME].tobytes() for i in range(0, len(pcm) - FRAME + 1, FRAME)]
    vad._run_analyzer(frames[0])  # noqa: SLF001 - warm-up (model load is a one-off per process)
    pauses, speaking = 0, False
    cpu0 = time.process_time()
    for frame in frames:
        state = vad._run_analyzer(frame)  # noqa: SLF001 - the same call Pipecat makes, without its thread hop
        if state == VADState.SPEAKING:
            speaking = True
        elif state == VADState.QUIET and speaking:
            pauses, speaking = pauses + 1, False
    vad_cpu_s = time.process_time() - cpu0

    turn = LocalSmartTurnAnalyzerV3(cpu_count=1)
    turn.set_sample_rate(RATE)
    floats = [u.astype(np.float32) / 32768 for u in utterances]
    turn._predict_endpoint(floats[0])  # noqa: SLF001 - warm-up
    checks = []
    for _ in range(3):
        for u in floats:
            cpu0 = time.process_time()
            turn._predict_endpoint(u)  # noqa: SLF001 - the model call made at each pause
            checks.append((time.process_time() - cpu0) * 1000)

    vad_ms_per_s = vad_cpu_s * 1000 / seconds
    check = percentiles(checks)
    pauses_per_s = pauses / seconds
    per_call_s = vad_ms_per_s + pauses_per_s * check["p50"]
    result = {
        **metadata(
            "voice_cpu",
            labels={
                "audio": "Deepgram-synthesized speech from the voice scripts, with 1.5 s pauses, 16 kHz mono",
                "models": "Silero VAD and Smart Turn v3 (ONNX, cpu_count=1), as configured in the app",
                "scope": "local model CPU only; STT and TTS run at the provider",
            },
        ),
        "audio_seconds": round(seconds, 1),
        "vad_cpu_ms_per_audio_s": round(vad_ms_per_s, 2),
        "end_of_turn_cpu_ms_per_check": check,
        "pauses_per_audio_s": round(pauses_per_s, 3),
        # Derived from the three measurements above, not measured directly:
        "derived_cpu_ms_per_call_second": round(per_call_s, 2),
        "derived_calls_per_core": int(1000 / per_call_s) if per_call_s else None,
    }
    for k in ("audio_seconds", "vad_cpu_ms_per_audio_s", "pauses_per_audio_s", "derived_cpu_ms_per_call_second"):
        print(f"{k}: {result[k]}")
    print(f"end_of_turn_cpu_ms_per_check: {check}")
    print(f"derived_calls_per_core: {result['derived_calls_per_core']}")
    print(f"wrote {save(result, 'voice_cpu')}")


if __name__ == "__main__":
    main()
