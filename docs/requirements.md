# Requirements
Filled by /kickoff from docs/source/assignment.md (cited as A§n) and docs/source/jd.md (cited as JD). There is no recruiter email in docs/source/; the recruiter notes in CLAUDE.md are the only record of it.

## Explicit requirements
**Product**
- A web app with an AI assistant that works over **text and live voice**, for **loan servicing** (A§3 Ch1, A§4 Experience).
- At least **three meaningful customer journeys**. Users can switch between questions and actions without repeating information they already gave (A§3 Ch1).
- It should feel like a product you could demo to an enterprise, "rather than a collection of disconnected API calls" (A§3 Ch1).

**Query engine (A§3 Ch2, A§2 Problem A)**
- Answers that combine structured account and transaction data, policies and business rules, calculations, context from earlier turns, and data from several backend systems.
- Must handle questions that document retrieval alone can't answer reliably. Example questions: why the EMI changed, prepaying ₹50,000, foreclosure without penalty, failed payments in the last 6 months, "what are my options".
- Answers must be customer-specific, explainable and verifiable (A§4 Accuracy). The design has to balance correctness, response time, flexibility and extensibility.

**Voice (A§3 Ch3, A§2 Problem B)**
- Voice uses the same information and capabilities as text.
- It must handle follow-ups, **interruptions (barge-in)** and **changes of intent**, as in the 3-turn EMI example in A§2 B.
- It must stay responsive when a query needs several backend calls or heavy computation. "We will evaluate the actual interaction", not just the STT/TTS wiring.

**Integrations and actions (A§3 Ch4, A§2 Problem C)**
- Build or simulate 5 systems: CRM, Loan Management, Payments, Policy Knowledge, Service Operations.
- These systems have **varied latency and intermittent failures** (A§2 C, A§4 Backend behavior).
- Retrieve information and execute at least one meaningful operation, e.g. a prepayment request, payment dispute, statement or ticket. Retrieval and actions should feel consistent to the user.

**Reusable platform capability (A§3 Ch5, A§2 Problem D)**
- At least one reusable capability, plus a **second workflow or product** (e.g. credit cards, insurance, collections) that uses it without rebuilding it. Reviewers want architecture and real extensibility, not a roadmap.

**Non-functional (A§4)**
- Responsiveness must be **measured**. The architecture should be able to evolve toward **1,000 concurrent conversations**. Customer data and authorized actions need appropriate controls.
- Synthetic data and mock services are allowed. Frameworks, models and infrastructure are our choice.

**Deliverables (A§5)**
- Working UI (text and voice), functional backend, reusable component shown in 2 workflows, latency evidence, a concise technical explanation, and a repo with run instructions.

**Review (A§6)**
- Live demo, architecture review, latency and performance discussion, path to production, plus a **new customer requirement given live**, possibly with a code change.
- Explicitly "not simply an LLM connected to a vector database".

## Implicit expectations (what reviewers will likely probe)
- **Correct numbers**: EMI, interest saved and tenure reduction should come from deterministic, tested code, not the LLM. The LLM picks tools and explains the results. Every figure should trace back to its source (which system, which policy clause, which formula).
- **Grounding over retrieval**: policy rules (prepayment charges, foreclosure eligibility) are better as structured, versioned rules than as free-text RAG. Expect the question "why not just RAG?".
- **Behaviour when a backend is slow or fails**: parallel fan-out, per-call timeouts, retries only for idempotent reads, partial answers that say what's missing, and an idempotency key on actions. This should be demoable on purpose by injecting a fault.
- **Voice latency**: time to first audio, streaming the LLM output into TTS, a short spoken acknowledgement while slow tools run, barge-in that cancels in-flight TTS and LLM generation, and how intent changes mid-tool-call are handled.
- **Authorization**: the customer's identity is tied to the session and injected server-side, never taken from the LLM. Actions need explicit user confirmation, are logged for audit and are scoped to the customer's own accounts. Expect a prompt-injection question: "ask about another customer's loan".
- **Extensibility**: what exactly a second workflow has to add (config, tools, rules) and what it reuses. This is also the likely target of the live curveball.
- **Observability**: per-turn traces with per-stage timings. JD Round 2 is production debugging with logs and metrics, so structured logs and trace IDs will pay off later.
- **Scale story**: what is stateless, where session state lives, LLM and STT/TTS rate limits and cost per conversation at 1k concurrent. A design and a small load test count for more than claims.
- **EM signals** (JD): pragmatic scope cuts, clear docs and ADRs, delivery within the timebox, and honesty about what isn't built.

## Constraints
- **Time**: about 3 days of effort (A§5). Calendar deadline: TBD.
- **Tech**: open choice. Hosted models and third-party infrastructure are allowed (A§5).
- **Data**: synthetic data and mock services are allowed (A§4).
- **Must run locally from the repo** with instructions (A§5 #6). It must be changeable live in the review (A§6).
- **Latency numbers** come only from harness runs, labelled as mocked or real providers (CLAUDE.md rule 6).

## Open questions (each with a proposed default)
1. **[Resolved: ADR-0002]** **Paid providers vs no-keys.** CLAUDE.md leans toward "runs with no paid API keys", but A§3 Ch3 evaluates the *actual* voice interaction, and an offline fake can't understand free-form speech. **Default:** use real hosted LLM and streaming STT/TTS for the demo, behind interfaces. Keep a fully faked mode (scripted LLM, text-only) for tests, CI and the backend latency bench. The README states clearly that keys are needed for the live demo.
2. **[Resolved: ADR-0003]** **Voice architecture: cascaded (STT→LLM→TTS) vs speech-to-speech realtime model.** **Default:** cascaded streaming with a browser WebSocket. It allows per-stage latency measurement and provider hot-swap, and keeps one engine shared with text. Speech-to-speech feels faster but hides the stages and splits the logic. Settle this in a /decide.
3. **[Resolved: ADR-0001, ADR-0007]** **Which reusable capability, and which second workflow?** **Default:** a declarative "workflow pack" (tools, rules, prompts, allowed actions, voice persona) on top of a shared orchestrator and resilient tool gateway. Second workflow: **credit card servicing** (e.g. why a bill is high, a late-fee reversal request), reusing CRM, Payments and Service Ops plus a new Cards mock.
4. **Calendar deadline and actual hours available.** **Default:** 3 working days of build after the decisions phase.
5. **[Resolved: ADR-0008]** **Authentication depth.** **Default:** a simulated login that picks a synthetic customer, with a session-bound customer_id. Actions need an in-conversation confirmation, plus a stub OTP for money-moving actions. No real IdP.
6. **Language.** The context mentions Indian languages, but the assignment doesn't. **Default:** English only, with Indian-English STT. Hindi/Hinglish is a stretch goal and a natural curveball candidate.
7. **[Resolved: ADR-0011]** **Hosting.** **Default:** local only (one command, optionally docker compose). No hosted URL unless asked.
8. **[Resolved: ADR-0009]** **How much of the 1,000-concurrency target to build.** **Default:** a stateless orchestrator, externalised session state (in-memory behind an interface, Redis as the production note), and a load test of the text and orchestrator path with a mocked LLM. Voice concurrency is described, not load-tested.
9. **Recruiter email.** It isn't in docs/source/. **Default:** treat the CLAUDE.md summary as accurate. If you have the email, add it to docs/source/.

## Proposed scope cuts
- **No telephony/PSTN or IVR integration.** Browser voice only. In the write-up, describe how a telephony gateway would plug in.
- **No vector database or embeddings by default.** Policy Knowledge is structured rules plus a small clause store with keyword/ID lookup and citations. Add retrieval only if a journey needs free-text policy Q&A.
- **No real auth provider, encryption-at-rest work or PII vault.** Use session-scoped identity, server-side injection, confirmation, an audit log and PII redaction in logs. Describe the production controls instead.
- **No admin UI for authoring workflows.** Workflows are config files.
- **No multilingual support** (see Q6).
- **No real scale infrastructure** (k8s, queues). Write a design note and run one load test.
- **Single LLM provider plus one fallback** for hot-swap, not a broad provider matrix.
- **Second workflow is thin**: 1–2 journeys that prove reuse, not a full card servicing product.
