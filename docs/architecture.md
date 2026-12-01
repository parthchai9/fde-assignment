# Architecture
Status: diagrams done. The other sections are written in the write-up phase.

## Problem and scope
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
## Failure modes and reliability
## Latency
See [latency.md](latency.md).
## Production path
## What I cut and why
