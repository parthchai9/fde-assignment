# Architecture
Status: diagrams done. The other sections are written in the write-up phase.

## Problem and scope
## Architecture (mermaid diagram)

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

## Key decisions
## Failure modes and reliability
## Latency
See [latency.md](latency.md).
## Production path
## What I cut and why
