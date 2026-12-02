# ADR-0006: Integration layer
Status: accepted    Date: 2026-12-01

## Context
- Five systems must be built or simulated: CRM, Loan Management, Payments, Policy Knowledge and Service Operations (A§2 C, A§3 Ch4).
- They have "different response times and may occasionally fail" (A§2 C). The requirements table lists "multiple APIs with varied latency and intermittent failures" (A§4).
- At least one meaningful action, with a consistent experience across retrieval and action (A§3 Ch4). Our actions are a payment dispute (J2) and a part-prepayment request (J3) (ADR-0001).
- Backend latency must be measured (A§5 #4), and the design must evolve toward 1,000 concurrent conversations (A§4).
- Already decided:
  - tools return data with sources and run in parallel, and actions run only after confirmation (ADR-0005);
  - one process, one-command run, no Node (ADR-0004);
  - key-free tests and failures that can be triggered on cue (ADR-0002);
  - an action that has been confirmed and sent is never cancelled (ADR-0003).

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. In-process mock classes behind typed interfaces | Cheapest; simplest tests | No network boundary: simulated timeouts, function-call latency, reads as "just functions"; real systems need a new adapter later |
| B. Mock systems as FastAPI HTTP services (mounted in-process, splittable by config), called through typed httpx clients behind a shared gateway | Real timeouts, cancellation and JSON contracts; real HTTP latency; production-shaped seam (real system = change base URL plus mapping); fast tests via ASGI transport | +0.3–0.5 day over A (estimate); in-process mocks share the event loop with the engine, which the load test must disclose |
| C. WireMock/Prism from OpenAPI plus Toxiproxy | Most realistic network faults; contract-first | Needs Docker/Java/Node, breaking ADR-0004; stateful actions and idempotent replay awkward; clunky live fault toggling |

## Decision
**Option B.** The gateway below is a reusable capability, and decision 7 builds on it.

1. **Mock services.**
   - One small FastAPI app per system, each with its own synthetic data and state (disputes and requests persist in memory).
   - They are mounted under `/mock/<system>` in the main app, so `make run` is still one process. A base-URL setting can point any of them at a separate process or a real system.
   - FastAPI publishes each mock's OpenAPI spec.
2. **Typed adapters.** One httpx adapter per system. It converts HTTP responses into pydantic models and attaches sources: system, record ID, as-of time. Tests use httpx's in-process ASGI transport, with no network.
3. **Gateway settings for each operation, from config.**
   - **Timeout:** each call has its own, and the whole turn has a deadline. Voice gets a tighter one.
   - **Retries:** reads only, at most one retry with jitter, and only if the turn's deadline allows.
   - **Circuit breaker for each system:**
     - it opens after repeated failures in a window;
     - when open, calls fail in under a millisecond instead of waiting for the timeout;
     - after a cool-down, a single trial request tests recovery.
   - Starting values are configuration to tune with the bench, not measurements.
4. **Partial answers, never silent gaps.**
   - Every result is marked `ok`, `degraded` or `unavailable`, with a reason.
   - Slow-changing data (loan terms, policy rules) falls back to the last good copy, labelled with its as-of time.
   - The engine says what it couldn't fetch and offers a retry or a ticket. Cards show the gaps.
5. **Action safety.**
   - Confirming an action creates a server-side idempotency key. Service Ops stores the keys, and replaying a key returns the original result.
   - If an action times out, the customer hears "status unknown, checking". We then look the request up by key, never by blind re-send.
   - An action that has been sent is never cancelled by barge-in.
6. **Fault injection.**
   - Named profiles: `normal`, `slow`, `flaky` and `down`, set per system. Randomness is seeded so tests and the bench are deterministic.
   - A runtime admin endpoint plus a dev panel in the UI, to trigger failures live in the demo.
7. **Telemetry.** Each call records a timing entry: system, operation, attempt, latency, outcome and breaker state. Decision 10 consumes these.
8. **No resilience library.** Retry and the circuit breaker are small, unit-tested code, readable in review, and they expose their state to the dev panel.

## Trade-offs accepted
- About half a day more than in-process mocks, for real network behaviour and a production-shaped seam.
- Mocks share the engine's process and event loop by default. Latency and load numbers say so, and splitting them out is configuration.
- Hand-written retry and breaker code instead of a library. That means more code to own, but it is visible, testable and demoable.
- The last good copy can be stale. It is always labelled with its as-of time, and never used for balances or payment status.

## What would change this decision
- The build runs long. Then fall back to option A: the same gateway and interfaces, with in-process adapters, which is a cheap swap.
- Contract-first work is emphasised. Then publish and version the generated OpenAPI specs and add contract tests, rather than moving to option C.
- The load test shows the in-process mocks distorting engine latency. Then run them as separate processes by default.

## Production note (what I'd do with more time)
- Adapters against real system APIs, with auth (mTLS or OAuth client credentials), schema validation and contract tests in CI.
- A shared circuit-breaker and rate-limit state across instances (e.g. Redis), plus per-system concurrency limits to protect fragile backends.
- Asynchronous actions through a durable outbox or queue, with reconciliation jobs for "status unknown" results.
- Response caching with explicit freshness rules for each data type, and a change feed where systems offer one.

## Amendment (2026-12-02, measurement)
- The trigger above fired: the in-process mocks distorted the load test. The load test now runs the mocks as a separate server (`bench/mock_server.py`), as this decision allowed; local runs and tests keep them in process. Details in the ADR-0009 amendment.
- The load test also showed the gateway's connection pools needed sizing: httpx keeps only a few idle connections per system by default, so under load most calls opened a new connection. The pool size is now a setting (`SERVICING_BACKEND_POOL_SIZE`, latency finding 10).
