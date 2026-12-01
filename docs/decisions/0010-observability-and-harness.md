# ADR-0010: Observability and latency harness
Status: accepted    Date: 2026-12-01

## Context
- What the sources say:
  - "Performance evidence: measurements of relevant conversational and backend latency" (A§5 #4).
  - "Responsive conversational experience with measured latency" (A§4).
  - The review includes "examination of latency and performance" (A§6).
  - Problem D lists per-use-case "operational monitoring" as something to stop rebuilding (A§2 D).
  - JD round 2 is "Production Debugging & Incident Management": logs, metrics, reliability issues, customer escalations.
- CLAUDE.md: every stage emits timing, latency is measured per stage and end to end, and numbers come only from harness runs labelled mocked or real.
- Already committed:
  - Pipecat's per-stage voice breakdown (ADR-0003, spike).
  - A timing record for every backend call (ADR-0006).
  - The test question set (ADR-0005) and attack test set (ADR-0008).
  - The load test and voice CPU measurement (ADR-0009).
  - Personal data masked in logs (ADR-0008).
- Gap from the spike: the time from speech start to bot audio stopping is not measured.
- Verified: Pipecat 1.17 ships OpenTelemetry tracing (`PipelineWorker(enable_tracing=...)` and a per-turn trace observer).
- One-command run, no extra infrastructure by default (ADR-0004).

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Structured JSON logs with trace and turn IDs; bench parses logs | Cheapest | No view of each turn's stages; joining voice and engine timings is manual; thin for a latency-focused review |
| B. Full OpenTelemetry with a local Jaeger or Grafana stack | Industry standard; best tooling | Docker for reviewers; the demo switches to another tool |
| C. Home-made in-process span recorder, dev-panel timeline, `/metrics` | No infrastructure; visible in the app | Reinvents OpenTelemetry; Pipecat's tracing unused or bridged |
| D. OpenTelemetry API for instrumentation, small in-process exporter to JSONL and the dev-panel timeline, optional OTLP export | Standard; voice joins the same trace; in-app timeline; no infrastructure by default; Jaeger one environment variable away | ~½–¾ day (estimate); OpenTelemetry SDK setup; Pipecat's span names are fixed |

## Decision
**Option D, with this harness.**

**Tracing and logs**
- One trace per turn, using the OpenTelemetry API. Spans:
  - turn → engine → LLM call (time to first token, tokens);
  - turn → engine → tool → gateway attempt (system, operation, attempt, outcome, breaker state);
  - number check;
  - action steps.
- Pipecat's tracing joins the same trace for the voice stages: speech detection, STT, end-of-turn detection, TTS.
- A small custom exporter writes spans to JSONL and feeds the dev panel's per-turn timeline view. Setting `OTEL_EXPORTER_OTLP_ENDPOINT` also exports to Jaeger or any OpenTelemetry backend.
- Every log line carries `trace_id` and `turn_id`. The UI shows each turn's trace ID, linking a complaint to its timeline, logs and audit records (ADR-0008).
- Personal data is masked before export (ADR-0008).

**Harness**
- **`make bench`:** mocked and key-free.
  - Scripted J1–J3 and the card journey run through the real engine, gateway and HTTP mocks.
  - Reports per stage: p50, p95 and p99 for the time the engine adds, backend calls, retries and partial answers.
  - **Failure runs:** each system set to `down`, `slow` or `flaky`. Report time until the breaker opens, partial-answer latency, and fast-fail latency while the breaker is open.
- **`make bench-real`:** needs keys.
  - The same scripts against real Claude: time to first token, turn time, tool accuracy and number-check violations.
  - The attack test pass rate.
- **`make load`:** the concurrency ramp (ADR-0009).
- **Voice:**
  - Each turn's breakdown is captured in the trace.
  - Manual voice runs are recorded with N stated.
  - **New metric:** speech start to bot audio stopping.
  - The offline CPU cost per voice session (ADR-0009).
- **Every result file records:** git commit, machine, date, mocked or real for each stage, model and provider, N and warmup.
- **`docs/latency.md`** tables are generated from result files by a script, never hand-edited.

## Amendment (2026-12-01, build)
- **Tracing as decided (option D).**
  - `servicing/telemetry.py` installs an OpenTelemetry SDK provider with an in-process buffer, indexed by trace, that feeds the dev-panel timeline and the bench. It can also write a JSONL file (`SERVICING_TRACE_FILE`), and exports over OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set and the exporter is installed.
  - Spans: `turn` (the root; first-sentence time), `llm` per model round (time to first token, tool-call count, number-check cost and drops), `tool`, `backend` per attempt (system, operation without IDs, attempt, outcome, breaker state; calls refused by an open breaker get a zero-length span) and `action`.
  - Log lines carry `trace=<id>`; turn events carry the trace ID to the UI.
- **Each turn is a root trace.** FastAPI 0.165 traces requests and WebSocket connections natively. Without a root, every turn on one connection would share its trace. The mock systems turn FastAPI's telemetry off: they stand in for external services, and calls are timed from the caller's side.
- **Mock latency varies.** Each call's latency is log-normal around its base (sigma 0.3, capped at 3×, seeded per system), so percentiles mean something. The spread is synthetic and labelled so.
- **Harness.** The bench and load test share `bench/harness.py`:
  - `make bench`: journeys from the packs' check sets plus an action submission, over loopback HTTP, then the failure matrix.
  - `make load`: a concurrency ramp in one process.
  - `bench/voice_check.py --save`: client-side reply and barge-in timing with real Deepgram.
  - `bench/voice_cpu.py`: local voice-model CPU.
  - `bench/evals.py --save`: the check set against a real model.
  Every result file records commit, machine, date and what was real or mocked. `make report` generates `docs/latency.md` from the newest files.
- **Not built yet:** Pipecat's own voice-stage spans aren't joined to the turn trace. Pipecat's per-stage breakdown is captured per turn in the voice results instead, as this decision's fallback allowed.

## Trade-offs accepted
- OpenTelemetry SDK setup and a custom exporter, instead of plain logs.
- The dev-panel timeline is a simple per-turn view, not a trace search tool. Jaeger covers that when needed.
- Manual voice runs have small N and one machine. They are labelled as indicative, not benchmarks.

## What would change this decision
- If Pipecat's OpenTelemetry spans prove awkward to join with ours, keep OpenTelemetry for the engine. Record the voice stages from Pipecat's latency observer (used in the spike) as span attributes.
- Under time pressure, use A for logs plus the bench JSON and drop the dev-panel timeline. The bench numbers matter more than the view.

## Production note (what I'd do with more time)
- Send traces, metrics and logs to a managed backend, sampling the traces: keep every error and slow turn, sample the rest.
- Dashboards and alerts against targets for speech-to-first-audio p95, tool error rate, breaker opens and number-check violations.
- Per-pack and per-tenant views, so a new workflow gets monitoring with no extra work (Problem D).
- Synthetic test calls in production, and recorded-call regression sets for voice quality.
