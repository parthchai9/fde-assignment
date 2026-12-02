# ADR-0012: Production story
Status: accepted    Date: 2026-12-01

## Context
- The review covers the "path to production" (A§6), and the system should be able to evolve toward 1,000 concurrent conversations (A§4).
- What exists, from ADRs 0001–0011 and their build amendments:
  - one stateless-per-turn process with in-memory state behind interfaces (sessions, audit);
  - six mock systems behind one resilient gateway;
  - Gemini on the free tier, behind an LLM interface;
  - Deepgram voice through Pipecat;
  - one trace per turn;
  - workflow packs as validated config.
- What was measured ([latency.md](../latency.md)):
  - the runtime adds a few milliseconds per turn;
  - the model dominates voice reply time;
  - one app process saturates at a few hundred concurrent conversations on the load test, and two processes give twice the throughput (ADR-0009 amendment, 2026-12-02);
  - the end-of-turn model dominates voice CPU;
  - on the free tier, the model provider is the main reliability risk.
- Not disclosed by Blue Machines, so not assumed: their hosting, routing, vendors, volumes and compliance mechanics (context.md).

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Lift and shift: run the current process on a VM with more cores | Nothing to build | One event loop caps out on the load test; in-memory state dies with the process; no failover |
| B. Scale out the stateless runtime: several app processes behind a load balancer, shared Redis for sessions, locks and UI events, Postgres for audit, a separate voice tier, real backends behind the existing gateway | Uses the seams already built (store and audit interfaces, adapters, gateway, packs); each step is independently testable with the existing bench | Multi-instance pieces to build: a distributed per-session lock and pub/sub; Redis and Postgres to operate |
| C. Re-platform onto a managed agent or voice platform | Less to operate | Gives up the engine guarantees (number check, actions confirmed in code, audit) or re-implements them on someone else's terms; vendor lock-in; loses the per-stage view |

## Decision
**Option B, in this order.** Each step has a measured trigger or a hard requirement behind it.

1. **State out of the process** (ADR-0009):
   - a Redis `SessionStore` with idle expiry, plus history trimming (ADR-0005);
   - a short Redis lock per session, or sticky routing by session;
   - Redis pub/sub behind `SessionEvents`;
   - a Postgres `AuditLog`, append-only, carrying the trace ID.
   Then rerun `make bench` and `make load` to measure the store's cost per turn, which is not measured yet.
2. **Scale out.** Several app processes per host behind a load balancer, sized from the load test's per-process knee, with headroom. Each process caps its concurrent turns (admission control), and the load balancer queues or sheds the rest, so overload doesn't show up as backend timeouts and open breakers (latency finding 4). Connection pools to the backends and the hosts' listen queues are sized deliberately (finding 10). Voice workers become their own CPU-sized tier, sized from the measured end-of-turn CPU, with sticky routing per call.
3. **Model reliability** (ADR-0002):
   - a paid tier;
   - a second provider as fallback through the same interface;
   - the check set run in CI against every model or prompt change, with pass thresholds, adversarial cases included (ADR-0008).
   Claude stays the planned primary.
4. **Real systems and identity.**
   - Adapters pointed at the lender's APIs, behind mTLS or OAuth.
   - Timeouts and breakers tuned per operation from traces. The breaker opens on a failure rate rather than consecutive attempts (latency finding 3).
   - A real identity provider (OIDC), step-up via a real OTP provider, and masking of personal data in logs and traces (ADR-0008).
5. **Operations** (ADR-0010):
   - OTLP export to a managed backend, keeping every error and slow turn;
   - alerts on first-audio p95, tool errors, breaker opens and number-check drops;
   - per-pack dashboards.
6. **Latency work on the measured contributors:**
   - a forced path for money questions, saving a model round trip (ADR-0005's pre-agreed fallback);
   - no retry after a timeout when the budget can't fit one;
   - barge-in on voice activity;
   - end-of-turn tuning from recorded calls.
7. **Packs as releases** (ADR-0007): versioned, gated on their check set, rolled out in stages, each conversation pinned to a pack version, and per-tenant packs if one codebase serves several businesses (an inference, not a stated fact).

## Trade-offs accepted
- Operating Redis and Postgres, and writing the two multi-instance pieces, rather than lifting and shifting.
- Sticky routing for voice calls: a lost instance drops its live calls, but the conversation resumes from the store on reconnect.
- The sizing note rests on a load test run on one laptop, with simulated model and backend latency and the asyncio event loop (uvloop was not usable on macOS under load; finding 9). It should be repeated on Linux hosts like production's before final sizing. Provider limits and cost per conversation still have to be added from provider documentation.

## What would change this decision
- **Measured store cost per turn is not small next to model time** (step 1's bench run): keep hot session state on the instance holding the conversation, with sticky routing, and write through to the store asynchronously.
- **A requirement for agent or supervisor roles, or many tenants:** add a policy engine (ADR-0008, option D) before scaling out.
- **Telephony at volume:** put a SIP gateway in front of the voice tier, and re-measure turn detection on narrowband audio.

## Production note (what I'd do with more time)
- A two-instance demo: kill one mid-conversation and show the turn resuming on the other from Redis (ADR-0009, option C).
- Load-test against real backends' staging environments, with production-like latency distributions instead of synthetic ones.
