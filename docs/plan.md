# Plan
Deadline: TBD | Build phase: started (2026-12-01) | Build time budget: ~3 days (A§5)

## Phases
- [x] 0 Discovery: /kickoff, fill requirements.md
- [x] 1 Decisions: settle the items below as ADRs (12 is written last, from the ADRs)
- [x] 2 Walking skeleton: thinnest end-to-end path, fakes everywhere, one-command run (J1 over text and voice, branch build/walking-skeleton)
- [x] 3 Depth: build the parts that show judgment (J2, J3, actions, workflow packs, cards workflow, number check)
- [x] 4 Measure: latency harness, real numbers (docs/latency.md, generated; Gemini free tier as the LLM, ADR-0002 amendment)
- [x] 5 Write-up and demo prep: /writeup, README, demo script (rehearsed end to end in Chrome with real voice, 2026-12-01)
- [ ] 6 Curveball rehearsal: /curveball several times

## Decisions (ordered; each blocks the ones below it)
1. [x] Scope and journeys: the 3 loan journeys, the action(s), the second workflow, and confirmed scope cuts (requirements.md Q3, cuts). See ADR-0001.
2. [x] Provider policy: hosted LLM/STT/TTS vs no-keys mode, and which vendors plus one fallback (Q1). See ADR-0002.
3. [x] Voice architecture: cascaded streaming vs speech-to-speech; barge-in, filler and cancellation model (Q2). See ADR-0003 (spike passed with mock LLM; real-Claude rerun pending).
4. [x] Language, runtime, framework. See ADR-0004.
5. [x] Query engine: LLM tool-calling over deterministic calculators and structured policy rules; provenance/citations; how multi-turn context is carried. See ADR-0005.
6. [x] Integration layer: mock services with latency/failure injection; timeouts, retries, circuit breaker, parallel fan-out, partial answers; action idempotency. See ADR-0006.
7. [x] Reusable capability and workflow configuration model: what a "workflow pack" contains and what a second workflow must add. See ADR-0007.
8. [x] Security and guardrails: session-bound identity, authorization for actions, confirmation, audit, PII in logs, prompt-injection handling. See ADR-0008.
9. [x] Session/state handling and the 1k-concurrency path. See ADR-0009.
10. [x] Observability and latency harness: traces, per-stage timings, bench and load test design. See ADR-0010.
11. [x] Test and mock strategy, packaging and local run. See ADR-0011.
12. [x] Production story: what changes at scale, what was cut and why (written last, from ADRs). See ADR-0012.

Removed from the original list: "compliance/guardrail placement" was merged into 8. "Agent logic and tool interfaces" was split into 5 and 6. "Per-customer configuration" became 7, since the assignment wants reuse across workflows rather than across customers.
