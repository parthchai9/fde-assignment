# SPIKE (throwaway): voice gate for ADR-0003

This proves or disproves the Pipecat choice before we build on it. Nothing here becomes src/ code as-is.

## Gates
1. J1 runs over browser voice through our own engine (Pipecat's tool loop is bypassed).
2. Barge-in stops bot audio promptly. Measured: user starts speaking → bot audio stops.
3. Per-stage metrics are emitted: endpointing, STT, LLM, TTS and user-stop → bot-speech.
4. Vendor choice is measured. **Scope reduced:** only Anthropic and Deepgram keys are available, so STT is Deepgram Nova and TTS is Deepgram Aura. Sarvam, Cartesia and ElevenLabs are not compared.

## Setup
```
cd spikes/voice
cp .env.example .env        # fill in ANTHROPIC_API_KEY and DEEPGRAM_API_KEY
uv sync
```

## LLM stage: real or scripted
With no `ANTHROPIC_API_KEY` set, the spike uses `scripted_engine.py`. It matches keywords and uses the same fake tools, latencies and filler, and simulates token streaming (TTFT 0.35 s).

Every results row records `"llm": "scripted-mock"` or the model ID. **LLM timings from scripted runs are mocked**; STT, TTS, endpointing and barge-in timings are real. To force a mode, set `SPIKE_ENGINE=claude|scripted`.

## Run
- Text-only engine check (no audio): `uv run check_engine.py`
- Voice: `uv run bot.py`, open http://localhost:7860/client/, allow the mic, click Connect.
- Model comparison: `SPIKE_MODEL=claude-sonnet-5-5 uv run ...` (also `claude-haiku-5-5`).

## Voice script (A§2 B / J1)
1. "My EMI went up this month. Why?" Expect the filler "Let me check your rate history" first; the tool is deliberately slow (1.5 s).
2. While the bot is answering, interrupt with "Actually, check my last payment first." Expect the bot to stop and answer the new question.
3. "Okay, if I prepay fifty thousand and keep the EMI the same, how much interest do I save?"

Raw timings are appended to `results/turns.jsonl` (kinds: `turn`, `breakdown`, `barge_in`, `tool`, `filler`).

## Results (2026-12-01)
Logs: `results/run1-echo-loop.jsonl`, `results/run2-echo-guard.jsonl`. **LLM stage = scripted-mock in both runs** (no Anthropic credits yet). STT, TTS, endpointing, turn detection and barge-in are real (Deepgram, laptop speakers, browser AEC on, one machine, N=7 voiced turns in run 2, so these are indicative only).

| Gate | Result |
|---|---|
| 1. J1 over browser voice through our engine | **Pass (with mock LLM).** All three turns, the filler before the slow tool, and parallel tools (1.5 s + 0.3 s finished together) worked through the adapter. Still to do: rerun with real Claude. |
| 2. Barge-in | **Pass after a fix.** Run 1 failed: speaker echo leaked past AEC, triggered VAD, and the bot interrupted and answered itself. Run 2 used `echo_guard.py`: no self-talk, two echoes suppressed (scores 1.00 and 0.67), and the user's real interruption worked and "felt natural". Bot audio stopped 3 ms after the interruption was accepted (pipeline-internal). **Not measured:** speech onset → acceptance, which now waits for 2 transcribed words. |
| 3. Per-stage metrics | **Pass.** Pipecat's latency observer gives endpointing, STT, turn detection, aggregation, TTS and pipeline per turn. |
| 4. Vendor choice | **Reduced.** Deepgram only. No STT/TTS comparison was made. |

**End of user speech → bot speech (run 2, real except the mock LLM, which adds ~0.35 s):**
- 3 turns: 1,584 / 1,758 / 1,818 ms. Turn detection was ~2 ms.
- 4 turns: 3,545 / 3,561 / 4,422 / 4,440 ms. Turn detection was 2.59–2.79 s.

**Finding: turn detection, not warmup.** The 2.7 s is not first-use warmup: it hit 4 of 7 turns, including "My EMI went up this month. Why?" in both sessions. Pipecat's default stop strategy is smart-turn v3 with a 3 s silence fallback (`STOP_SECS = 3` in `base_smart_turn.py`), and 0.2 s endpointing + ~2.7 s adds up to that fallback. So the classifier judged those utterances incomplete, and we waited out the timeout. This is the largest single latency cost found, bigger than STT + TTS combined.

**Implications for the build:**
- Echo handling is our responsibility. Keep the 2-word start rule plus echo-overlap suppression as an explicit, tested stage. Its cost is slower barge-in onset, which we must instrument (from VAD start to bot audio stop).
- Tune turn-taking: lower the smart-turn fallback (e.g. 1–1.5 s), or use a transcript-based stop strategy, then measure. Do this in the build harness, not the spike.
- The echo threshold is tight: a misheard greeting echo scored 0.67 against a 0.6 cut-off.
