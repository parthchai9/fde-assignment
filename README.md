# FDE Take-Home — Blue Machines
Status: built and measured; write-up in [docs/architecture.md](docs/architecture.md). Two workflows run on one shared runtime, over text and live voice: home loans (three journeys, two confirmed actions) and credit cards (one journey, one confirmed action). Each is a workflow pack, a folder of config. Six mock backend systems sit behind them. The LLM is Google Gemini when `GEMINI_API_KEY` is set (free tier), and a scripted stand-in otherwise. Latency and failure measurements are in [docs/latency.md](docs/latency.md).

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
Sign in as a synthetic customer (Asha Rao has the richer data) and try the journeys. Both customers hold a home loan and a credit card: switch product with the toggle above the chat. The suggestion chips under the chat cover each journey.

| Journey | Ask | What happens |
|---|---|---|
| J1 Explain and simulate | *"My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?"*, then *"What about reducing the EMI instead?"* | Rate history and the rate-reset clause; prepayment figures from the calculator |
| J2 Failed payments → dispute | *"Did any of my EMI payments fail in the last 6 months?"*, then *"Please dispute that charge"* | Each bounce charge judged against policy; a dispute is proposed for the one that shouldn't apply |
| J3 Options → prepayment | *"What are my options to close the loan early?"*, then *"Go ahead with a prepayment of ₹50,000"* | Lock-in, charges and the foreclosure amount across three systems; a part-prepayment request |
| Cards: bill → fee reversal | *"Why is my credit card bill higher this month?"*, then *"Can you waive the late fee?"* | The two bills compared by category, with the late payment from Payments; the late fee judged against the once-a-year waiver rule, then a reversal request (Vikram Shah's waiver is already used, so his is refused) |

**Workflow packs.** A product's assistant is a folder under `packs/`: `pack.yaml` (instructions, which shared tools it uses, which actions need a one-time code, voice fillers, suggestions), `rules.yaml` (its policy clauses: rule type plus synthetic values) and `evals.yaml` (questions with the tools and figures each must produce). Logic stays in typed Python; YAML only names it and sets values. Packs are checked at startup, and a mistake stops the app with a message naming the file and field. The cards pack reuses the runtime, the Payments and Service Operations systems, the service-requests tool and the action flow, and adds the Cards system, three tools and one rule type.

**Every figure comes from a tool.** Before a sentence the model wrote reaches the screen or the speaker, each figure in it must match a value a tool returned in the conversation (or one the customer said). A sentence that fails is dropped and shows up in the Dev panel under *Number check*.

**Actions are confirmed by the customer, in code.** The assistant only proposes: a confirmation card shows exactly what will be submitted. Approve with the button or by saying "yes" (or "no"). A part-prepayment moves money, so it also needs a one-time code; the demo shows it in the Dev panel under *Stub SMS* instead of sending one. Each request is sent once with an idempotency key, and every outcome lands in the *Audit trail*.

**Keys** go in `.env` at the repo root (copy `.env.example`; it's gitignored).

| Key | Without it | With it |
|---|---|---|
| none | Text chat in **scripted mode** (UI banner): replies routed by keyword; tools, backend calls and every figure are real code | — |
| `GEMINI_API_KEY` | Scripted replies | **Gemini** (`gemini-3.5-flash-lite`, minimal thinking) chooses tools and words the answers. Change the model with `SERVICING_GEMINI_MODEL`; force scripted with `SERVICING_LLM=scripted` |
| `DEEPGRAM_API_KEY` | No mic button | **Voice**: click 🎙, allow the mic, talk. Interrupt the bot any time. Transcripts and cards appear in the chat |

**Failure on cue.** Open **Dev panel** (top right) to switch any backend system to `slow`, `flaky` or `down`. Answers degrade honestly: partial results, cached policy clauses labelled as cached, a breaker that opens after repeated failures and then fails fast. The panel shows breaker states and every backend call with its attempt and outcome.

For actions, set `serviceops` to `slow` before confirming: the request is made but its reply arrives after the timeout. The app then looks the request up by its key instead of sending it again, and reports it done (marked *reconciled* in the audit trail). Set it to `down` and the customer is told that nothing was submitted.

**Tracing.** Every turn is one OpenTelemetry trace: model rounds (with time to first token), tools, each backend attempt, the number check and action steps. Click a turn's time in the chat for its timeline in the Dev panel; log lines carry the trace ID. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to also send traces to Jaeger or similar.

Voice works best in Chrome. Use headphones or speakers. An echo guard stops the bot from hearing itself.

## Test
```
make test         # all tests, key-free
make smoke        # end-to-end smoke test only
make evals        # every pack's evals.yaml: tool selection, figures, grounding (scripted LLM: proves the harness, not model accuracy)
uv run --env-file .env python bench/evals.py --llm gemini --pause-s 12 --save   # the same against Gemini (free tier: keep the pauses)
make bench        # mocked latency bench: journeys, per-stage timings, failure matrix
make load         # concurrency ramp against one app process (mocks and load generators in separate processes)
make load-scaleout  # the same against 2 app processes
make report       # regenerate docs/latency.md from bench/results/
make lint
make voice-check  # headless voice run against a running app: synthesized speech in, transcript and timings out (needs DEEPGRAM_API_KEY)
```

## Layout
- `packs/`: one folder per workflow pack (`loans`, `cards`).
- `src/servicing/packs/`: pack models, the loader with startup validation, and the eval runner.
- `src/servicing/runtime/`: engine (tool loop), number-grounding check, LLM interface with the Gemini adapter and the scripted LLM, sessions, the action flow (confirmation, one-time code, audit).
- `src/servicing/telemetry.py`: OpenTelemetry setup and the in-process span buffer behind the dev-panel timeline.
- `src/servicing/assembly.py`: wires the runtime; shared by the app, tests and benches.
- `src/servicing/tools/`: the shared tool catalog (typed tools with sourced results; figures come from `finance.py` and `statements.py`). Action specs in `tools/actions.py`.
- `src/servicing/rules/`: policy rules as code (prepayment, foreclosure, bounce charges, fee waiver) and the rule-type registry; their values come from the packs' `rules.yaml` via the Policy system.
- `src/servicing/gateway/`: the single path for backend calls, plus typed adapters.
- `src/servicing/mocks/`: the mock backend systems as HTTP services with synthetic data, answering as of a fixed business date (1 December 2026): the five the assignment names (CRM, Loan Management, Payments, Policy Knowledge, Service Operations) plus Cards for the second workflow.
- `src/servicing/voice/`: Pipecat voice pipeline, the bridge to the engine, echo guard, speech formatting.
- `src/servicing/web/`: FastAPI app and the static UI (plain browser WebRTC for voice).
- `bench/`: measurement and check scripts; `bench/results/` holds the result files that `docs/latency.md` is generated from.
- `spikes/`: throwaway experiments, labelled as such.

## Architecture and decisions
- [Architecture and write-up](docs/architecture.md): diagrams, key decisions, failure modes, latency summary, production path, what was cut
- [Stack](docs/stack.md): every service, package and tool, local or online, why it was picked, and what production uses instead
- [Decision log](docs/decisions/README.md): ADRs 0001–0012
- [Demo script](docs/demo.md): the live walkthrough, and where likely new requirements land in the code

## Latency
See [docs/latency.md](docs/latency.md).
