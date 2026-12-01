# FDE Take-Home — Blue Machines
Status: depth phase. Three loan journeys run end to end over text and live voice, across five mock backend systems, with two confirmed actions. The LLM step is scripted until Claude is wired in. Workflow packs, the second workflow and measurement are still to come (see [docs/plan.md](docs/plan.md)).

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
Sign in as a synthetic customer (Asha Rao has the richer data) and try the journeys. The suggestion chips under the chat cover each one.

| Journey | Ask | What happens |
|---|---|---|
| J1 Explain and simulate | *"My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?"*, then *"What about reducing the EMI instead?"* | Rate history and the rate-reset clause; prepayment figures from the calculator |
| J2 Failed payments → dispute | *"Did any of my EMI payments fail in the last 6 months?"*, then *"Please dispute that charge"* | Each bounce charge judged against policy; a dispute is proposed for the one that shouldn't apply |
| J3 Options → prepayment | *"What are my options to close the loan early?"*, then *"Go ahead with a prepayment of ₹50,000"* | Lock-in, charges and the foreclosure amount across three systems; a part-prepayment request |

**Actions are confirmed by the customer, in code.** The assistant only proposes: a confirmation card shows exactly what will be submitted. Approve with the button or by saying "yes" (or "no"). A part-prepayment moves money, so it also needs a one-time code; the demo shows it in the Dev panel under *Stub SMS* instead of sending one. Each request is sent once with an idempotency key, and every outcome lands in the *Audit trail*.

**Keys** go in `.env` at the repo root (copy `.env.example`; it's gitignored).

| Key | Without it | With it |
|---|---|---|
| none | Text chat in **scripted mode** (UI banner): replies routed by keyword; tools, backend calls and every figure are real code | — |
| `DEEPGRAM_API_KEY` | No mic button | **Voice**: click 🎙, allow the mic, talk. Interrupt the bot any time. Transcripts and cards appear in the chat |
| `ANTHROPIC_API_KEY` | Scripted replies | Claude (wired in a later phase) |

**Failure on cue.** Open **Dev panel** (top right) to switch any backend system to `slow`, `flaky` or `down`. Answers degrade honestly: partial results, cached policy clauses labelled as cached, a breaker that opens after repeated failures and then fails fast. The panel shows breaker states and every backend call with its attempt and outcome.

For actions, set `serviceops` to `slow` before confirming: the request is made but its reply arrives after the timeout. The app then looks the request up by its key instead of sending it again, and reports it done (marked *reconciled* in the audit trail). Set it to `down` and the customer is told that nothing was submitted.

Voice works best in Chrome. Use headphones or speakers. An echo guard stops the bot from hearing itself.

## Test
```
make test         # all tests, key-free
make smoke        # end-to-end smoke test only
make lint
make voice-check  # headless voice run against a running app: synthesized speech in, transcript and timings out (needs DEEPGRAM_API_KEY)
```

## Layout
- `src/servicing/runtime/`: engine (tool loop), LLM interface, scripted LLM, sessions, the action flow (confirmation, one-time code, audit).
- `src/servicing/tools/`: typed tools with sourced results; figures come from `finance.py`. Action specs in `tools/actions.py`.
- `src/servicing/rules/`: policy rules as code (prepayment, foreclosure, bounce charges); their values come from the Policy system.
- `src/servicing/gateway/`: the single path for backend calls, plus typed adapters.
- `src/servicing/mocks/`: the five mock backend systems (CRM, Loan Management, Payments, Policy Knowledge, Service Operations) as HTTP services with synthetic data, answering as of a fixed business date (1 December 2026).
- `src/servicing/voice/`: Pipecat voice pipeline, the bridge to the engine, echo guard, speech formatting.
- `src/servicing/web/`: FastAPI app and the static UI (plain browser WebRTC for voice).
- `bench/`: measurement and check scripts.
- `spikes/`: throwaway experiments, labelled as such.

## Architecture and decisions
- [Architecture](docs/architecture.md)
- [Decision log](docs/decisions/README.md)

## Latency
See [docs/latency.md](docs/latency.md).
