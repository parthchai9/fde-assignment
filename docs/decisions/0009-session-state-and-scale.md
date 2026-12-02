# ADR-0009: Session state and the 1,000-concurrency path
Status: accepted    Date: 2026-12-01

## Context
- The assignment gives behaviour, not a storage design:
  - move between questions and actions "without repeatedly providing information already available in the conversation" (A§3 Ch1);
  - answers that use "context from previous conversational turns" (A§3 Ch2);
  - "change topics" in voice (A§2 B);
  - "architecture capable of evolving toward 1,000 concurrent customer conversations" (A§4).
  Where state lives, its lifetime and the concurrency rules are our choices.
- Our CRM mock has "interaction history" (A§2 C). That is a natural place to record conversation outcomes, but it is not a requirement.
- State already defined:
  - **Conversation:** message history with tool results; typed session state with customer, active pack, pending action and its expiry, last scenario (ADR-0005, 0007, 0008).
  - **Durable:** the audit log, action records and idempotency keys (ADR-0006, 0008).
  - **Per connection:** the voice pipeline, the WebRTC connection and the text WebSocket.
  - **Per instance:** circuit-breaker state (ADR-0006).
- Text and voice share one session, and barge-in cancels the in-flight turn (ADR-0003), so events for one session can race.
- One process, one-command run, no extra infrastructure (ADR-0004).
- Resolves requirements.md open question 8, how much of the 1,000-concurrency target to build.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. In-process session dict, no abstraction | Cheapest | Restart loses all; no scale-out; the 1,000 story means rewriting the state layer |
| B. A session-store interface (in-memory now), stateless turns, versioned saves, one turn at a time per session; Redis described | Small build; the parts that decide scaling are built; a handoff or channel switch reads the same record | Single instance in the demo; restart loses sessions locally |
| C. B plus a Redis backend and a two-instance kill demo | Shows the system surviving the loss of an instance | +~½ day (estimate); Redis via Docker or brew breaks the one-command default |
| D. Event-sourced conversations | Audit and replay built in | Most new machinery; every read rebuilds state; over-built for 3 days |

## Decision
**Option B, plus measurements.**

1. **Session store interface.**
   - Load, save with a version check, delete, and expiry.
   - The in-memory version is the default. A shared test suite runs against any backend.
   - The production backend is Redis, described but not built.
2. **Stateless turns.**
   - Each turn loads the session, runs and saves it.
   - The engine and gateway hold no conversation state between turns.
   - The customer's identity comes from the signed session (ADR-0008).
3. **One turn at a time per session.**
   - A lock per session, plus turn IDs.
   - A new turn, whether from barge-in or a new text message, cancels the in-flight one.
   - Late results from a cancelled turn are dropped.
   - A version conflict on save is retried once on the newer state, then logged.
4. **Lifetimes.**
   - Sessions expire after idle time.
   - History is trimmed by turn count (ADR-0005).
   - Pending actions expire (ADR-0008).
   - Durable records are kept apart from session state and outlive it: audit log, action records and idempotency keys.
5. **Voice.**
   - Media state stays with the instance holding the connection. Production would route each connection to one instance and keep it there.
   - Conversation state lives in the store, so a reconnect, or switching between text and voice, resumes the same session.
6. **Measurements.** Every figure comes from a run and is labelled.
   - **Text and orchestrator path:** a load test with the scripted LLM and in-process mocks, ramping concurrent conversations toward 1,000. Report p50 and p95 for the time the engine adds, and the point where one process saturates. The report states that the mocks share the process (ADR-0006).
   - **Voice cost per session:** feed recorded audio through voice detection and the end-of-turn model offline, and measure CPU per audio-second. That gives voice sessions per core. No headless WebRTC load rig.
   - **Provider limits:** LLM tokens per minute, and concurrent streams for STT and TTS, cited from documentation.
   - These feed a sizing note in the write-up: instances, cores, which limit binds first, and cost per conversation.
7. **Optional, not committed: CRM write-back.** At session end, write a short conversation outcome to the CRM mock's interaction history, so a later conversation or a human agent can see it. We build it only if time allows, or if the live requirement asks for continuity or handoff.

## Trade-offs accepted
- The local demo is a single instance, and a restart loses conversations. Scale-out is designed and measured but not demonstrated across instances.
- A lock per session serialises a customer's own turns. That's correct for one conversation, but a turn waits behind a cancelled one until cancellation completes.
- The voice capacity estimate comes from offline CPU measurement, not from end-to-end concurrent voice calls.

## What would change this decision
- If time remains after the build, add C. The shared test suite makes a Redis backend about 2 hours (estimate), plus the two-instance demo.
- If replaying calls or audit becomes the focus, in review or the live requirement, add an append-only event log next to B for debugging and replay. It would not become the source of state.
- If the load test shows a single process saturating well below the target, go multi-worker sooner. That means the Redis backend becomes required, not optional.

## Production note (what I'd do with more time)
- Redis, or another managed store, for sessions, with idle expiry, plus shared circuit-breaker and rate-limit state.
- Separate tiers that scale on their own: stateless API and engine instances behind a load balancer, and voice instances that keep each connection on one instance.
- Durable stores for audit and action records, separate from session state, with retention rules.
- Admission control and backpressure based on provider rate limits: queue or shed load before hitting LLM, STT or TTS limits, rather than failing mid-conversation.
- Per-tenant quotas and cost tracking per conversation.

## Amendment (2026-12-02, measurement): the load test runs the real app in separate processes
- **Why.** The first load test ran the runtime and the mock systems on one event loop, in one process. So its knee measured the runtime plus six mock systems, and it left out sign-in, the WebSocket and logging. ADR-0006 named this trigger ("the load test shows the in-process mocks distorting engine latency: then run them as separate processes").
- **What changed** (`bench/load.py`, `bench/mock_server.py`):
  - The app runs as `make run` starts it, one process per instance.
  - The mocks run in their own server with several workers.
  - Separate load-generator processes act as customers making visits: sign in, open the chat WebSocket, ask a few journeys.
  - CPU is measured per process, so a step where the harness was the limit is flagged.
  - `make load-scaleout` runs the same against two app processes.
- **What it found** ([latency-findings.md](../latency-findings.md), findings 4, 9 and 10):
  - One process saturates well below the earlier estimate, once every turn carries its real costs.
  - Past the knee, overload shows up as backend timeouts and open breakers, that is, as partial answers.
  - Two processes give twice the throughput.
  - Two defaults needed setting: the backend connection pool, now `SERVICING_BACKEND_POOL_SIZE`, and the host's listen queue.
  - On macOS, uvloop accepted connections too slowly under load, so the test uses the asyncio loop.
- **Effect on this decision.** The "What would change this decision" trigger has fired: one process saturates well below 1,000 conversations, so multiple processes, and with them the Redis session store, are required for the target, not optional. Admission control per process moves from the production note to the production path (ADR-0012).
