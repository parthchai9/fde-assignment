# ADR-0002: Provider policy
Status: accepted    Date: 2026-12-01

## Context
- Live voice is judged as a real interaction (A§3 Ch3), and fakes cannot understand free-form speech.
- Backends fail intermittently (A§4), and reviewers will want to see failover on cue.
- Latency must be measured (A§4) from repeatable harness runs labelled mocked or real (CLAUDE.md rule 6).
- Code may be changed live in the review (A§6), so tests must run fast and without keys.
- This resolves requirements.md open question 1: CLAUDE.md's "no paid keys" leaning conflicts with a real voice demo.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Real providers only | Cheapest to build | Tests and bench need keys and network; failover can't be triggered on cue; noisy numbers; fragile demo |
| B. Real for demo, fakes behind the same interfaces for tests and bench | Failover can be injected and tested; mocked bench isolates our overhead; key-free tests; provider swap is config | About +0.5 day; fakes can drift from real behaviour |
| C. Browser speech recognition and synthesis + one hosted LLM | Only one key | No server-side speech timing or swap; coarse barge-in; quality varies by browser; weak on the dimension reviewers say they judge |
| D. Fully local open models | No keys | Slow on a laptop; weaker tool-calling (judgement, not measured); heavy setup |

## Decision
**Option B.** Every stage (LLM, STT, TTS) sits behind a small interface with three implementations: a real primary, a fallback (real or degraded), and a fake with configurable latency and failure injection.

- **LLM: Claude.**
  - The model is chosen by a measured spike on J1. Candidates are Opus 5.5, Sonnet 5.5 and Haiku 5.5, each at low effort. We compare time to first token, total turn time and tool-selection correctness.
  - Until the spike data exists, the default is `claude-opus-5-5` at low effort. Moving to a smaller tier is the owner's call, made on that data.
  - Fallback: a second Claude model through the same interface, then a degraded mode ("can't answer right now, shall I raise a ticket?").
- **STT/TTS:**
  - One streaming server-side vendor for each, chosen in decision 3 after a short spike. Candidates to evaluate, not assumed: Deepgram, Cartesia, ElevenLabs, Sarvam.
  - Degraded fallback: browser speech recognition and synthesis.
- **Key-free mode:** `make test` and `make bench` (labelled mocked) run with no keys. They use a scripted LLM keyed by intent and fake STT/TTS. The demo and `make bench-real` need keys, and the README says so.
- **Data:** only synthetic customer data is ever sent to providers.

## Amendment (2026-12-01, build): Gemini instead of Claude
- **Why.** The owner has no Anthropic credits, and found a free Gemini tier. The engine depends only on the LLM interface (`stream(system, history, tools)`), so this is a new adapter (`runtime/gemini_llm.py`, google-genai SDK) and one setting, not an engine change. Claude stays the documented production choice; its adapter is the same shape.
- **Selection.** `SERVICING_LLM=auto` uses Gemini when `GEMINI_API_KEY` is set and the scripted stand-in otherwise. Tests and the mocked bench stay key-free.
- **Model.** Chosen from what the free key could reach on the day, by measured first-token time on a short prompt: several models returned 503 (overloaded), timed out, or were closed to new users. `gemini-3.5-flash-lite` with minimal thinking answered fastest and passed most of the check set. Thinking is set by level, because the Gemini 3 models reject a zero thinking budget. Every measurement records the model ID.
- **What the free tier changes.** Rate limits and overloads are routine, so model failures are now handled in the engine: an error, or no output for `SERVICING_LLM_STALL_TIMEOUT_S` (12 s), ends the turn with a short "can't answer right now" reply instead of hanging. The SDK's own silent retries had otherwise left a turn waiting for minutes. A paid tier, or a second provider as fallback (this decision's option B), is the production fix.
- **Thought signatures.** Tool calls keep the provider's opaque signature in session history and send it back, as Gemini's thinking models require.

## Trade-offs accepted
- About 0.5 day spent on interfaces and fakes.
- The same-vendor LLM fallback does not survive a vendor-wide outage. Cross-vendor fallback is a config change but is not integrated.
- The scripted LLM covers only known phrasings: it is for tests and bench only, never the demo.
- The demo depends on paid keys and network.

## What would change this decision
- If no server-side STT handles Indian English well enough in the spike, browser speech becomes the voice primary, documented as a known weakness.
- If paying for more than one vendor key is unwanted, use Claude plus browser speech, keeping the fakes.
- If reviewers stress vendor-wide outages, integrate a second LLM vendor as a real fallback (about +0.5 day).

## Production note (what I'd do with more time)
- Cross-vendor LLM and speech fallback driven by health checks and a circuit breaker.
- Per-tenant provider routing.
- Contractual data processing terms and region pinning with each vendor.
- Continuous canary calls against real providers, feeding the latency dashboards.
