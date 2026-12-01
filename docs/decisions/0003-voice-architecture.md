# ADR-0003: Voice architecture
Status: accepted    Date: 2026-12-01

## Context
- Reviewers evaluate the actual voice interaction, including follow-ups, interruptions and changes of intent, and expect it to stay responsive while backends are slow (A§3 Ch3, A§2 B).
- Voice must use the same information and capabilities as text (A§3 Ch3).
- ADR-0002 fixes Claude as the LLM, with each stage swappable behind an interface and key-free fakes.
- Latency must be measured per stage (A§4).
- The build budget is about 3 days, and code may be changed live in the review.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Hand-built cascaded pipeline over WebSocket | Full control, no framework | About 1–1.5 days on plumbing (estimate); race-condition risk in barge-in and cancellation |
| B. Speech-to-speech realtime model | Least voice work, built-in barge-in | A second non-Claude brain, so voice and text can diverge; stages hidden; conflicts with ADR-0002 |
| C. Cascaded pipeline on a voice-agent framework (Pipecat) with our engine as the LLM step | Turn-taking, barge-in, transport and metrics come off the shelf; vendor swap is config; telephony transports exist (unverified) | Framework learning curve; its built-in LLM/tool loop must be bypassed; live-change friction |
| D. Push-to-talk, turn-based | Cheapest | Fails A§3 Ch3: no barge-in, silence during slow calls |

## Decision
**Option C: Pipecat, cascaded STT → our engine → TTS.**

The framework's LLM step is a thin adapter that calls the shared query engine. Text and voice therefore share one engine, one set of tools and one session.

**Interaction design**
- **Turns.** Every utterance gets a turn ID. New speech cancels in-flight TTS, LLM generation and pending reads, and late results from a cancelled turn are dropped. An action that has been confirmed and dispatched is never cancelled: it completes and is reported in the next turn. Confirmation is the commit point.
- **Responsiveness.** LLM output streams into TTS sentence by sentence. When the engine plans a slow tool call, it speaks a short acknowledgement immediately. Parallel fan-out is covered in decision 6.
- **Change of intent.** It starts a new turn. The session keeps the superseded question, so the assistant can offer to return to it.
- **Voice style.** Short spoken answers, with numbers verbalised naturally. The UI shows full detail as cards (EMI table, payment list) at the same time.
- **Metrics per turn.**
  - End of speech → final transcript.
  - LLM time to first token.
  - TTS time to first byte.
  - **End of user speech → first audio** (the headline metric).
  - Barge-in stop time.

**Gate: a half-day spike before committing.** It must show four things:
1. J1 runs over browser voice into the engine.
2. Barge-in stops audio promptly.
3. Per-stage metrics are emitted.
4. STT and TTS vendors are chosen from measurements: Deepgram vs Sarvam on Indian-English clips for STT, Cartesia vs ElevenLabs on time to first byte for TTS.

Pipecat's current API and vendor support are unverified until this spike runs.

**Consequence.** The backend is Python. The rest of the stack is decided in decision 4.

## Spike outcome (2026-12-01)
Details and raw logs: `spikes/voice/README.md`. The LLM stage was a scripted mock (no Anthropic credits); everything else ran on real Deepgram.
- **Gates 1–3 pass**, so Pipecat stays. The engine adapter worked: our tool loop, filler, parallel tools, and cancellation via CancelledError.
- **Gate 4 reduced** to Deepgram STT and TTS only. No vendor comparison.
- **New requirement: echo-safe barge-in.** On laptop speakers, the default VAD-only interruption let the bot interrupt and answer itself. The fix is an echo guard: interruptions need ≥2 transcribed words, and transcripts that overlap recent bot speech are dropped. It stopped self-talk while real interruptions still worked. It becomes an explicit, tested stage. Cost: barge-in onset waits for words. Onset is not yet measured.
- **New risk: turn detection latency.** In 4 of 7 turns, the default smart-turn stop strategy fell back to its 3 s silence timeout, giving 3.5–4.4 s end of speech → bot speech. The other turns took 1.6–1.8 s. Tuning turn-taking is a build task with a measured target.
- **Still open:** rerun with real Claude to settle the ADR-0002 model choice.

## Trade-offs accepted
- We depend on a framework and its abstractions, which may slow a live code change in that layer.
- Voice is cascaded, so it gives up the lower perceived latency a speech-to-speech model might offer.
- The spike costs about half a day.

## What would change this decision
- The spike fails, or the framework fights the engine adapter: fall back to option A, keeping the same turn and cancellation design and using vendor endpointing.
- Hand-built ownership is valued over time-to-build: choose A.
- A strong preference for a TypeScript stack: consider the LiveKit Agents Node SDK, or A.

## Production note (what I'd do with more time)
- A telephony/SIP transport.
- Self-hosted voice activity detection and turn detection tuned on real call audio.
- Per-language STT and TTS routing.
- Recorded-call evaluation sets for barge-in and endpointing quality.
- Region-local media servers for latency.
