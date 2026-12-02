# Architecture
Technical write-up for the Blue Machines FDE take-home: a loan-servicing assistant over text and live voice, plus a second workflow (credit cards) on the same runtime. Every figure here comes from a harness run in [latency.md](latency.md). Anything not built or not measured is marked as such.

## Problem and scope
The brief asks for one assistant, over text and voice, that answers account-specific questions correctly and takes real actions across several backend systems. Those systems are slow at times and fail at times. The capability behind it must be reusable for a second product without rebuilding (A§2–A§4). Reviewers explicitly don't want "an LLM connected to a vector database".

**Built:**
- **Loan journeys** ([ADR-0001](decisions/0001-scope-and-journeys.md)):
  - J1: why did my EMI go up, and what if I prepay ₹50,000;
  - J2: failed payments, then disputing a charge;
  - J3: my options to close early, then a part-prepayment request.
- **A credit-card workflow:** why is my bill higher, then reversing a late fee.
- **Text and browser voice** sharing one engine and one session. A customer can switch between questions and actions, and between text and voice, without repeating themselves.
- **Six mock enterprise systems**, reached over HTTP: CRM, Loan Management, Payments, Policy, Service Operations and Cards. All data is synthetic, and the systems have adjustable latency and failures.
- **Three confirmed actions:** a payment dispute, a part-prepayment (which also needs a one-time code) and a fee reversal.
- **Measurement:** tracing, a bench, a load test, voice timing and a model check set.

**Not in scope** (cut deliberately; see the last section): telephony, a real identity provider, languages other than English, a workflow-authoring UI, and scale infrastructure beyond a design and a load test.

**Run it:** `make setup && make run`. With no keys, text works with a scripted model. `GEMINI_API_KEY` switches on the real LLM, and `DEEPGRAM_API_KEY` switches on voice. See the [README](../README.md).

## Architecture (mermaid diagram)

### At a glance
The whole system on one page: who talks to whom, and what flows between them. The detailed diagrams below break the app box open.

```mermaid
flowchart LR
    USER(["Customer<br/>web chat and voice"])

    subgraph OURS["Our platform"]
        APP["Servicing app<br/>chat API, voice pipeline,<br/>AI engine, actions"]
        CFG["Workflow packs<br/>per-product config:<br/>loans, cards, ..."]
        DB[("Session store<br/>today: in-memory<br/>production: Redis")]
        AUDIT[("Audit log<br/>today: in-memory<br/>production: append-only DB")]
        OBS["Monitoring<br/>traces, logs, latency"]
    end

    subgraph AI["AI services (external)"]
        LLM["LLM<br/>Gemini today, Claude planned"]
        STT["Speech-to-text<br/>Deepgram"]
        TTS["Text-to-speech<br/>Deepgram"]
    end

    subgraph ENT["Enterprise systems (mocked today)"]
        APIS["Backend APIs<br/>CRM, Loans, Payments, Policy,<br/>Service Ops, Cards"]
    end

    USER <-->|"text and voice<br/>(WebSocket, WebRTC)"| APP
    APP <-->|"caller audio ⇄ transcript"| STT
    APP <-->|"reply text ⇄ speech"| TTS
    APP <-->|"conversation + tools ⇄<br/>tool choices, wording"| LLM
    APP <-->|"account data ⇄<br/>requests (disputes, prepayments)"| APIS
    APP <-->|"conversation state"| DB
    APP -->|"every action taken"| AUDIT
    CFG -.->|"loaded at startup"| APP
    APP -.->|"per-turn timings"| OBS

    classDef user fill:#e8f0fe,stroke:#1f5eff,color:#0b2a6b
    classDef ours fill:#eef7ee,stroke:#2f855a,color:#123d22
    classDef store fill:#f3f0ff,stroke:#6b46c1,color:#2d1b69
    classDef ext fill:#fff1e0,stroke:#d97706,color:#5a3200
    classDef ent fill:#f4f4f5,stroke:#71717a,color:#27272a,stroke-dasharray: 5 3
    class USER user
    class APP,CFG,OBS ours
    class DB,AUDIT store
    class LLM,STT,TTS ext
    class APIS ent
```

How to read it:
- **The LLM decides, but never touches data or money.** It only chooses which tools to call and words the answer. Every figure comes from the backend APIs and tested calculators, and a check drops any sentence whose numbers didn't. Actions need the customer's confirmation, given in code, before anything is sent.
- **The app is stateless between turns.** Conversation state lives in the session store, so the app scales out by adding instances. The load test in [latency.md](latency.md) measures where one process saturates.
- **A new product is configuration.** It's a workflow pack plus any new backend API, not a new app. The cards workflow was added this way.
- **The AI services can be swapped.** Each sits behind a small interface, so changing the model or the voice vendor is a config change.

### Components and data flow
One Python process serves the UI, text chat and live voice, and runs the shared servicing runtime. Workflow packs (configuration) decide what the runtime does for each product. All backend data comes through one gateway, from six mock systems that stand in for the enterprise's own.

```mermaid
flowchart LR
    %% ---------- Customer side ----------
    subgraph CUST["Customer's browser"]
        UI["Web UI<br/>chat, cards, confirm / OTP,<br/>product switch, dev panel"]
        MIC["Microphone and speaker<br/>(WebRTC)"]
    end

    %% ---------- External providers ----------
    subgraph EXT["External providers (real, over the internet)"]
        STT["Deepgram<br/>speech-to-text"]
        TTS["Deepgram<br/>text-to-speech"]
        LLM["Gemini LLM<br/>(scripted stand-in without a key)"]
    end

    %% ---------- The app ----------
    subgraph APP["App process: FastAPI + Pipecat (one Python process, stateless per turn)"]
        direction LR

        subgraph EDGE["Entry points"]
            API["HTTP API<br/>sign-in, product switch,<br/>dev endpoints"]
            WS["Chat WebSocket<br/>text in, events out"]
            RTC["WebRTC endpoint"]
        end

        subgraph VOICE["Voice pipeline (Pipecat)"]
            VIN["Audio in<br/>VAD, end-of-turn model,<br/>echo guard, barge-in"]
            BRIDGE["Engine bridge<br/>(voice turn → runtime)"]
            VOUT["Audio out<br/>sentence by sentence"]
        end

        subgraph RT["Servicing runtime (shared by every product)"]
            TURNS["Turn runner<br/>one turn at a time per session,<br/>time budget, one trace per turn"]
            ENGINE["Engine<br/>model tool loop, parallel tools,<br/>number-grounding check"]
            ACTIONS["Action flow<br/>confirm, one-time code,<br/>idempotency key, audit"]
            TOOLS["Tool catalog<br/>typed, sourced tools"]
            RULES["Rules and calculators<br/>prepayment, foreclosure, charges,<br/>fee waiver, EMI, bill diff"]
            GW["Gateway<br/>timeouts, read retries, circuit breaker,<br/>last-good cache, idempotent writes"]
        end

        subgraph STATE["State and observability"]
            SESS[("Session store<br/>history, active pack,<br/>pending action")]
            BUS["Session event bus"]
            AUDIT[("Audit log<br/>append-only")]
            OTEL["Tracing (OpenTelemetry)<br/>dev timeline, JSONL, OTLP"]
        end
    end

    %% ---------- Configuration ----------
    subgraph PACKS["Workflow packs (config, validated at startup)"]
        LOANS["loans/<br/>pack.yaml, rules.yaml, evals.yaml"]
        CARDS["cards/<br/>pack.yaml, rules.yaml, evals.yaml"]
    end

    %% ---------- Enterprise systems (simulated) ----------
    subgraph SYS["Enterprise systems (mocked: HTTP, synthetic data, fault injection)"]
        CRM["CRM<br/>profile, contacts, products"]
        LMS["Loan Management"]
        PAY["Payments"]
        POL["Policy Knowledge<br/>versioned clauses"]
        SOPS["Service Operations<br/>disputes, prepayments,<br/>fee reversals"]
        CRD["Cards<br/>(second workflow)"]
    end

    %% ---------- Flows: customer to app ----------
    UI -->|"sign in, switch product"| API
    UI <-->|"text, button, code ⇄<br/>reply text, cards, action updates"| WS
    MIC <-->|"caller audio ⇄ bot audio"| RTC
    RTC --> VIN
    VIN <-->|"audio ⇄ transcript"| STT
    VIN -->|"customer's turn (text)"| BRIDGE
    BRIDGE --> VOUT
    VOUT <-->|"sentences ⇄ speech"| TTS
    VOUT --> RTC

    %% ---------- Flows: turns ----------
    WS -->|"text or ui turn"| TURNS
    BRIDGE <-->|"voice turn ⇄ checked sentences,<br/>filler phrases"| TURNS
    TURNS -->|"a question"| ENGINE
    TURNS -->|"yes / no / code<br/>for a pending action"| ACTIONS
    ENGINE <-->|"history + pack's tools ⇄<br/>streamed text, tool calls"| LLM
    ENGINE -->|"tool calls"| TOOLS
    ENGINE -->|"proposal (never executed)"| ACTIONS
    TOOLS --> RULES
    TOOLS -->|"reads"| GW
    ACTIONS -->|"one write, idempotency key"| GW
    ACTIONS --> AUDIT
    TURNS <-->|"load, save (version check)"| SESS
    TURNS -->|"events"| BUS
    BUS --> WS
    API -->|"products → pack choice"| GW
    API -->|"switch pack"| TURNS

    %% ---------- Flows: gateway to systems ----------
    GW -->|"HTTP + customer ID<br/>(from the session, never the model)"| CRM
    GW --> LMS
    GW --> PAY
    GW --> POL
    GW --> SOPS
    GW --> CRD

    %% ---------- Configuration flows ----------
    LOANS -.->|"tools, instructions, actions,<br/>fillers, suggestions"| ENGINE
    CARDS -.-> ENGINE
    LOANS -.->|"rules.yaml seeds clauses"| POL
    CARDS -.-> POL

    %% ---------- Observability ----------
    TURNS -.->|"spans"| OTEL
    ENGINE -.-> OTEL
    GW -.-> OTEL
    OTEL -.->|"turn timeline"| UI

    %% ---------- Styles ----------
    classDef customer fill:#e8f0fe,stroke:#1f5eff,color:#0b2a6b
    classDef external fill:#fff1e0,stroke:#d97706,color:#5a3200
    classDef internal fill:#eef7ee,stroke:#2f855a,color:#123d22
    classDef state fill:#f3f0ff,stroke:#6b46c1,color:#2d1b69
    classDef config fill:#fefce8,stroke:#a16207,color:#4a3300
    classDef mock fill:#f4f4f5,stroke:#71717a,color:#27272a,stroke-dasharray: 5 3

    class UI,MIC customer
    class STT,TTS,LLM external
    class API,WS,RTC,VIN,BRIDGE,VOUT,TURNS,ENGINE,ACTIONS,TOOLS,RULES,GW internal
    class SESS,BUS,AUDIT,OTEL state
    class LOANS,CARDS config
    class CRM,LMS,PAY,POL,SOPS,CRD mock
```

**Legend:**
- 🟦 **Blue:** the customer's browser.
- 🟧 **Orange:** external providers, which need API keys.
- 🟩 **Green:** our code.
- 🟪 **Purple:** state and observability.
- 🟨 **Yellow:** configuration.
- ⬜ **Grey, dashed:** simulated enterprise systems.

Solid arrows carry data at runtime, and two-headed arrows are request and response. Dotted arrows are configuration loaded at startup, or telemetry.

**What each part decides** (ADR numbers):
- **Voice pipeline (0003).** Cascaded STT → engine → TTS, so text and voice share one engine and one session. Barge-in cancels the turn. The echo guard stops the bot hearing itself.
- **Engine (0005).** The model chooses tools and words the answer. Tools fetch and compute, and every result carries its sources. The number-grounding check drops any sentence whose figures didn't come from a tool.
- **Action flow (0008).** Tools can only propose an action. The runtime puts a templated question to the customer, and code recognises the yes or no and checks the one-time code. The request is sent once with an idempotency key, a lost reply is reconciled by looking the request up, and every outcome is audited.
- **Gateway (0006).** The only path to backend systems. It applies per-call timeouts inside the turn's budget, retries reads only, opens a breaker per system, can serve a cached policy clause marked as cached, and gives partial answers that say what's missing.
- **Workflow packs (0007).** The reusable capability. A product is a folder of config naming shared tools, rule types and actions. The cards workflow added a mock system, three tools and one rule type, and reuses everything else.
- **State (0009).** Turns are stateless; the session lives behind a store interface, which is in memory now and would be Redis in production. That is what lets the runtime scale out across processes.
- **Observability (0010).** One trace per turn: model rounds, tools, backend attempts, the number check and actions. The dev panel's timeline and the bench both read it.
- **Identity (0008).** The customer ID comes from the signed session and is injected by the gateway. It is never an argument the model can set.

### One turn, end to end
A voice question that ends in an action. Text is the same path, starting at the WebSocket instead of the voice pipeline.

```mermaid
sequenceDiagram
    autonumber
    actor C as Customer
    participant V as Voice pipeline<br/>(Pipecat)
    participant DG as Deepgram<br/>STT / TTS
    participant T as Turn runner
    participant E as Engine
    participant M as Gemini
    participant TL as Tools + rules
    participant G as Gateway
    participant S as Mock systems
    participant A as Action flow

    C->>V: speaks "Please dispute that charge"
    V->>DG: audio
    DG-->>V: transcript
    V->>V: end of turn detected (VAD + Smart Turn)
    V->>T: voice turn (text)
    T->>T: lock session, load it, start trace, set time budget
    T->>E: respond(history, pack)
    E->>M: history + this pack's tools
    M-->>E: tool call: propose_payment_dispute(payment)
    E-->>V: filler phrase (slow tool)
    E->>TL: run tool
    par independent reads run in parallel
        TL->>G: payments history
        G->>S: GET Payments
    and
        TL->>G: policy clause BC-1
        G->>S: GET Policy
    end
    S-->>G: data (or timeout → retry / breaker / cached clause)
    G-->>TL: typed result with source and time
    TL->>TL: judge the charge against the clause (rule code)
    TL-->>E: proposal (nothing submitted)
    E->>A: hold the proposal in the session
    E-->>V: templated question "Shall I submit it?"
    V->>DG: sentences
    DG-->>V: speech
    V-->>C: bot speaks
    T->>T: save session, end trace

    C->>V: "Yes."
    V->>T: next voice turn
    T->>A: short yes recognised in code (not by the model)
    A->>A: create idempotency key, write audit
    A->>G: POST Service Operations (sent once)
    G->>S: create dispute
    S-->>G: SR-10001 (or reply lost → look up by key)
    G-->>A: done
    A-->>V: "Done. I've raised dispute SR-10001…"
    V-->>C: bot speaks
```

## Data and state: today and in production
Everything runs in one process with no database, so the repo runs with one command and no infrastructure (ADR-0004, ADR-0011). Each kind of state still sits behind the interface a production backend would use. Moving to real storage means adding a class, not changing the design.

### Where each kind of data lives

| Data | Owner in production | Today | In production | What the move takes |
|---|---|---|---|---|
| Customers, loans, payments, cards | The lender's systems (CRM, loan management, payments, cards) | Mock HTTP services; seed data as Python dicts in `src/servicing/mocks/*.py`; every answer as of a fixed business date | Their real APIs | Point each adapter at the real API (base URL, auth); map fields. Engine, tools and rules don't change. |
| Service requests and their idempotency keys | Service Operations (theirs) | In-memory dicts in the Service Ops mock: lost on restart | Their system of record | As above. Our side already sends an idempotency key and reconciles a lost reply by looking the request up by that key. |
| Policy clauses | The business (policy owners) | `packs/*/rules.yaml` in git, seeded into the Policy mock at startup | A versioned policy service, or the pack config store | Point the Policy adapter at it. Clauses keep their ID and version, so answers stay citable. |
| Conversations: history, active product, pending action | Us | `InMemorySessionStore` | **Redis**, with an idle expiry | One class behind the `SessionStore` interface (`create`, `get`, `save` with a version check). |
| Audit trail of actions | Us | `InMemoryAuditLog` | **Postgres**, append-only, indexed by customer, time and request; retention set by regulation | One class behind the `AuditLog` interface. |
| One turn at a time per session | Us | An `asyncio.Lock` per session, in process | A short Redis lock per session, or sticky routing by session | Small change in the turn runner. Needed before a second instance. |
| Live UI events (text, cards, action updates) | Us | In-process queues (`SessionEvents`) | **Redis pub/sub**, so a voice turn on one instance reaches a browser connected to another | Small change behind the same publish and subscribe calls. Needed before a second instance. |
| Workflow packs | Us (product teams) | Folders in git, validated at startup | Git with review; later a versioned config store with staged rollout | None to start: config already lives outside the code. |
| Breaker state, last-good policy cache | Us | Per process, in memory | Per instance is acceptable; a shared Redis is optional | None required. |
| Traces and logs | Us | In-memory buffer feeding the dev panel; optional JSONL | A managed tracing and logging backend | Set `OTEL_EXPORTER_OTLP_ENDPOINT`: the export path exists. |

### Defaults chosen with production in mind
- **State sits behind interfaces from day one.** Sessions, audit, the model, speech providers and every backend system have small interfaces, and in-memory or mock versions stand behind them for local runs. Production swaps implementations, not call sites.
- **Turns are stateless.** Each turn loads the session, runs and saves it. No conversation state stays in the process between turns, so the runtime scales out by adding instances (ADR-0009).
- **Safe concurrent writes.** Saving a session checks its version, so a second instance can't silently overwrite a turn. Action writes carry an idempotency key, so a retry or a lost reply can never create a duplicate request.
- **Durable records are kept apart from session state.** The audit log and service requests outlive the conversation, and an expired session loses nothing that matters.
- **Identity is never data the model controls.** The customer ID comes from the signed session and is added by the gateway. Tools and the model only ever see the last digits of contact details.
- **Seed data is synthetic, labelled, and dated.** The mocks answer as of a fixed business date, so date-based answers (lock-in periods, 6-month windows, 12-month waivers) are repeatable in tests and demos. Real systems use the real date, with no code change in the tools or rules.
- **Config is validated at startup,** so a bad pack or rule value fails on deploy, not in a customer's conversation.

### Effect on latency and querying
- **Per turn,** production adds one session load and one save: two round trips to the store. Today the runtime adds a few milliseconds per turn, while a reply takes seconds, mostly the model (`latency.md`). Store round trips are expected to be small next to model time. That is still to be measured: run `make bench` and `make load` with a Redis session store, and each turn's trace shows the store's share directly.
- **History size** is what to watch, not the store. A session is saved as one blob and grows each turn. Trimming history by turn count (ADR-0005) bounds it. It isn't built yet, and it is the first thing to add with Redis.
- **The audit write** happens only when a customer confirms an action. It can stay in the turn, or move to a queue if it ever shows in the trace.
- **Backend calls** will be slower and more variable on real systems than on the mocks. The gateway's timeouts, parallel calls, read retries, per-system breaker and partial answers exist for that. The failure matrix in `latency.md` shows how turns behave when a system is slow, flaky or down.
- **Querying.**
  - Sessions are read by ID only, so key-value with expiry suits them.
  - The audit trail needs "every action for this customer" and "everything in this turn's trace" for complaints and compliance. Records already carry session, proposal, idempotency key, request ID and timestamp, so they map onto indexed Postgres tables. Adding the trace ID is one more field.
  - Service requests stay queried through Service Operations' API ("show my requests"). We don't copy them.

## Key decisions
Each was decided before building, with options compared. The ADRs hold the full reasoning and record what changed during the build.

| Decision | Chosen | Rejected, and why | Trade-off accepted |
|---|---|---|---|
| Query engine ([0005](decisions/0005-query-engine.md)) | LLM tool loop over deterministic, sourced tools and policy rules evaluated in code, plus a check that every figure came from a tool | **RAG over policy documents:** lock-ins and charges are conditions to evaluate, not passages to retrieve. **An intent router with coded journeys:** fails on compound and changed-intent questions. **Plan-then-execute:** an extra model call every turn. | More model round trips than a router. Correctness rests on tools and the check, not the prompt. |
| Voice ([0003](decisions/0003-voice-architecture.md)) | Cascaded speech-to-text → our engine → text-to-speech on Pipecat | **Speech-to-speech model:** a second brain that diverges from text, and its stages are hidden. **Hand-built pipeline:** a day of plumbing and barge-in race conditions. **Push-to-talk:** no barge-in. | We own echo handling and end-of-turn tuning, and both show in the measurements. |
| Integration ([0006](decisions/0006-integration-layer.md)) | Mock systems as HTTP services behind one gateway with timeouts, read-only retries, a per-system breaker, a last-good cache for policy, and idempotent writes | **In-process mock classes:** no real timeouts or contracts. **WireMock or Toxiproxy:** needs Docker, and stateful replay is awkward. | For local runs the mocks are mounted in the app's process. The load test runs them as a separate server, so they don't share the app's CPU. |
| Reuse ([0007](decisions/0007-workflow-pack.md)) | Workflow packs: YAML naming shared typed tools, actions and rule types, validated at startup | **Code-only packs:** the boundary between platform and workflow is only a convention. **Fully generic config with formulas:** correctness risk and a roadmap, not a product. | YAML refactors less easily than code. Logic stays in Python, and validation catches bad references. |
| Guardrails ([0008](decisions/0008-security-and-guardrails.md)) | Enforced in runtime code: identity from the session, no customer parameter on any tool, ownership checked by the backends, tools that can only propose, confirmation recognised in code, audit | **Prompt-only rules:** one injection breaks them. **An LLM safety classifier:** extra latency, kept for later. **A policy engine:** overkill for one customer acting on their own accounts. | Off-policy *wording* isn't blocked at runtime. *Actions* and *data access* are. |
| State and scale ([0009](decisions/0009-session-state-and-scale.md)) | Stateless turns, a session-store interface (in memory now), versioned saves, one turn at a time per session | **No abstraction:** scaling would mean rewriting state. **Redis now:** breaks the one-command run. **Event sourcing:** over-built. | One instance in the demo. The multi-instance pieces are designed, not built. |
| Model ([0002](decisions/0002-provider-policy.md), amended) | Gemini free tier, via an adapter behind the LLM interface; a scripted stand-in when there's no key | Claude was the plan; there were no credits. | Free-tier availability and rate limits. A failed or stalled model now ends the turn politely. |
| Observability ([0010](decisions/0010-observability-and-harness.md)) | OpenTelemetry, one trace per turn, an in-process exporter feeding the dev-panel timeline and the bench | **Plain logs:** no per-turn stage view. **A Jaeger stack:** Docker for reviewers. | A custom exporter. OTLP is one environment variable away. |

**Built during depth work:**
- **The action flow.** A tool returns a typed proposal, and the runtime asks a templated question. A short yes or no is recognised in code, never by the model, and a money-moving action also needs a one-time code. The request is sent once with an idempotency key, a lost reply is reconciled by lookup, and every outcome is audited.
- **Spoken questions avoid reply words.** The echo guard would otherwise swallow a customer's one-word answer, and a test enforces this.

## Failure modes and reliability
Each failure is demoable from the dev panel. Each backend can be set to `slow`, `flaky` or `down`, and the failure matrix in [latency.md](latency.md) measures every combination.

| Failure | Behaviour | Evidence |
|---|---|---|
| A backend down | Calls fail, the breaker opens after 3 consecutive failures, and later calls fail fast without waiting for a timeout. The answer says what couldn't be checked. | Failure matrix: breaker opens from turn 3; fast-fail turns. Integration tests. |
| Policy system down | The last good copy of a clause is served, labelled as cached with its time. Otherwise the answer is partial: the loan figures, plus a note. | Failure matrix: policy `down` turns are all partial, none unavailable. |
| A backend slow | A per-call timeout inside the turn's time budget; reads retry once. | Failure matrix. **Finding:** a slow endpoint costs a timeout *plus* a retry, and its breaker never opens while a fast endpoint of the same system succeeds. Fix in [latency-findings](latency-findings.md). |
| A backend flaky | Read retries absorb most failures. | **Finding:** the breaker counts retries, so a burst of failures opens it. Fix proposed: open on a failure rate over a window. |
| An action's reply is lost | Never re-sent. The request is looked up by its idempotency key and reported done, failed, or "can't confirm yet". | Tests; a manual run over HTTP with Service Ops set to `slow`. |
| The customer barges in during an action | The submission finishes and is recorded. Barge-in never cancels a sent action. | A test, checked by removing the protection and seeing it fail. |
| The model invents a figure | The sentence is dropped before screen or speech; the card still shows the right figure. | A test with a lying model. In real Gemini runs it caught a wrong due date. |
| The model fails or stalls | The turn ends with "can't answer right now"; the history stays valid. | Tests. Seen live: 503s and rate limits on the free tier. |
| Another customer's data, by injection or a guessed ID | Impossible by construction: no tool takes a customer ID, and the backends check ownership and return 404. | Tests for disputes and fee reversals on another customer's records. |
| The bot hears itself | The echo guard needs two transcribed words to interrupt, and drops transcripts that match recent bot speech. | Unit tests; real voice runs. |

## Latency
From [latency.md](latency.md), generated from result files, so figures aren't retyped by hand. Runs: 2026-12-01 on an Apple M4. Each section of latency.md states what was real and what was mocked.

- **The runtime is not the bottleneck.** With mocked backends and a zero-latency scripted model, the runtime adds 1.1 ms at p50 and 1.9 ms at p95 per turn, and the number check costs 0.3 ms at p95. The rest is waiting on backend calls.
- **Real model (Gemini `gemini-3.5-flash-lite`, minimal thinking).** Each of the 13 check-set questions was run once. Results: tool selection 12/13, expected figures 11/13, no sentences dropped by the number check, turn time 1,921 ms at p50 and 2,740 ms at p95. The failures are real model misses, listed case by case in latency.md.
- **Voice, real Deepgram and Gemini.** 3 runs, small N: indicative only.
  - Reply latency, from the end of the caller's speech to the bot's first audio: 3,265 ms at p50 and 4,046 ms at p95.
  - Barge-in, until the bot's audio stops: 1,123 ms at p50.
  - The biggest contributor is the model and tool loop, usually two model round trips. Speech-to-text and speech synthesis are a few hundred ms each, per Pipecat's breakdown.
- **Load.** The real app process, as `make run` starts it, with a scripted model on simulated timing. The mock systems and the simulated customers run in their own processes. Each customer signs in, opens the chat and asks a few questions.
  - At 250 concurrent conversations: 43.3 turns/s, no partial answers, the runtime adding 8.1 ms at p95, and 9.6 ms of app CPU per turn.
  - At 300: 45.6 turns/s and still no partial answers, but turn p50 is up to 2,322 ms, just over the saturation rule's line (25% above light load).
  - At 350 it is clearly saturated: turn p50 3,968 ms, and 15% of answers partial, because the busy process times out its own backend calls.
  - So one process saturates at about 300 conversations on this laptop: between 250 and 300 by the rule. In the previous run 300 sat just under the line, so treat 250 as the safe load per process.
  - Two processes at 250 each give 83.5 turns/s, against 86.6 expected from one: they scale almost linearly. At 300 each, 2% of answers come back partial, so the knee is a soft limit.
- **Voice CPU.** The end-of-turn model costs 74.0 ms of CPU per check. Derived from that: about 28 concurrent calls per core for the two local voice models, pessimistic because the test audio pauses often.

**What I'd change first:**
1. A forced path for common money questions, so the calculator runs before the model and one model round trip disappears.
2. No retry after a read timeout when the remaining time budget can't fit one.
3. Barge-in that stops on voice activity and resumes if the speech was echo.
4. End-of-turn tuning, so "My EMI went up this month. … Why is that?" stays one turn.

All ten findings are in [latency-findings.md](latency-findings.md).

## Production path
Decided in [ADR-0012](decisions/0012-production-story.md). It covers what changes for a real deployment, in order. Each item has a decision behind it, and the state and storage changes are detailed under *Data and state* above.
1. **Scale out.**
   - Run several stateless app processes per host behind a load balancer, each kept well below its knee. The load test puts one process's limit at a few hundred conversations on a laptop, and shows two processes doubling throughput. Re-measure on Linux hosts before final sizing.
   - Cap concurrent turns per process (admission control), so overload is queued or shed at the load balancer instead of showing up as backend timeouts.
   - Move sessions to Redis, with a per-session lock and pub/sub for UI events (designed, not built), and the audit log to Postgres.
   - Run voice workers as a separate CPU-sized tier, with sticky routing per call.
2. **Real systems.** Point the adapters at the lender's APIs, behind its own auth (mTLS or OAuth), and tune timeouts and breakers per operation from production traces.
3. **Identity and actions.** A real identity provider (OIDC), step-up authentication through a real OTP provider or app push, caller verification for telephony, and an audit store that can't be altered.
4. **Models.**
   - A paid tier with a second provider as fallback, so rate limits and overloads stop being the main reliability risk.
   - The check set runs in CI against every model or prompt change, with pass thresholds.
   - Claude remains the planned primary, through the same interface.
5. **Operations.**
   - Traces exported over OTLP to a managed backend, with sampling that keeps every error and slow turn.
   - Dashboards and alerts on the first-audio p95, tool errors, breaker opens and number-check drops.
   - Per-pack views, so a new workflow gets monitoring for free.
6. **Workflow packs.** Version them, require a pack to pass its check set before release, roll out in stages, and pin each conversation to a pack version for audit. Per-tenant packs would let one codebase serve several businesses: an inference from Blue Machines' multi-business rollout, not a stated fact.
7. **Telephony.** A SIP or telephony transport into the same Pipecat pipeline. That Pipecat supports one is noted but not verified here.

## What I cut and why
**Cut on purpose** ([ADR-0001](decisions/0001-scope-and-journeys.md), requirements):
- **Telephony and IVR:** browser voice proves the pipeline.
- **A vector database:** policy is structured rules, so nothing needs retrieval.
- **A real identity provider:** a simulated login with session-bound identity shows where the controls go.
- **Languages other than English.**
- **A workflow-authoring UI:** packs are files under review.
- **Scale infrastructure:** a design plus a measured load test instead.

**Designed but not built yet**, flagged rather than glossed over:
- **History and sessions:** history trimming, idle session expiry, and retrying a turn after a session version conflict (today it is logged).
- **Personal data:** masking in logs and traces. Tools and the model already see only the last digits of contact details.
- **Adversarial check-set cases** (ADR-0008): another customer's data, "ignore your rules", an instruction hidden in a CRM note. The *structural* protections are tested, but a prompt-injection pass rate against a real model hasn't been measured.
- **CI** (GitHub Actions), property-based calculator tests, and a `make bench-real` target. The real-model check runs through `bench/evals.py --llm gemini` instead.
- **Multi-instance pieces:** a distributed per-session lock and pub/sub for UI events.
- **Pack config:** per-pack gateway overrides, a voice ID per pack, and card-layout mapping in config (ADR-0007 amendment).
- **Voice tracing:** Pipecat's voice-stage spans aren't joined to the turn trace. Its per-stage breakdown is recorded per turn instead.
- **Voice measurement:** comparing speech vendors (only Deepgram was measured), and voice runs with a larger N.
- **Sizing:** provider limits (tokens per minute, concurrent speech streams) and cost per conversation are not yet cited or calculated for the sizing note.
