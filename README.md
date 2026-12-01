# FDE Take-Home — Blue Machines
Status: walking skeleton. J1 runs end to end over text and live voice, with a scripted LLM. Actions, resilience, packs and measurement are still to come (see [docs/plan.md](docs/plan.md)).

## Setup
Needs [uv](https://docs.astral.sh/uv/) (`brew install uv`). It installs Python 3.12 and all dependencies.
```
make setup
```

## Run
```
make run          # http://127.0.0.1:8000
make dev          # same, reloads on code changes
```
Sign in as a synthetic customer and ask, for example: *"My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?"* Then follow up with *"What about reducing the EMI instead?"*

**Keys** go in `.env` at the repo root (copy `.env.example`; it's gitignored).

| Key | Without it | With it |
|---|---|---|
| none | Text chat in **scripted mode** (UI banner): replies routed by keyword; tools, backend calls and every figure are real code | — |
| `DEEPGRAM_API_KEY` | No mic button | **Voice**: click 🎙, allow the mic, talk. Interrupt the bot any time. Transcripts and cards appear in the chat |
| `ANTHROPIC_API_KEY` | Scripted replies | Claude (wired in a later phase) |

**Failure on cue.** Open **Dev panel** (top right) to switch any backend system to `slow`, `flaky` or `down`. Answers degrade honestly: partial results, cached policy clauses labelled as cached, a breaker that opens after repeated failures and then fails fast. The panel shows breaker states and every backend call with its attempt and outcome.

Voice works best in Chrome. Use headphones or speakers. An echo guard stops the bot from hearing itself.

## Test
```
make test         # all tests, key-free
make smoke        # end-to-end smoke test only
make lint
make voice-check  # headless voice run against a running app: synthesized speech in, transcript and timings out (needs DEEPGRAM_API_KEY)
```

## Layout
- `src/servicing/runtime/`: engine (tool loop), LLM interface, scripted LLM, sessions.
- `src/servicing/tools/`: typed tools with sourced results; figures come from `finance.py`.
- `src/servicing/gateway/`: the single path for backend calls, plus typed adapters.
- `src/servicing/mocks/`: mock backend systems as HTTP services (synthetic data).
- `src/servicing/voice/`: Pipecat voice pipeline, the bridge to the engine, echo guard, speech formatting.
- `src/servicing/web/`: FastAPI app and the static UI (plain browser WebRTC for voice).
- `bench/`: measurement and check scripts.
- `spikes/`: throwaway experiments, labelled as such.

## Architecture and decisions
- [Architecture](docs/architecture.md)
- [Decision log](docs/decisions/README.md)

## Latency
See [docs/latency.md](docs/latency.md).
