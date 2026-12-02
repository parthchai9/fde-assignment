# Stack
Everything this repo uses, what it does, why it was picked, and what production would use instead. **Kept** means the same choice holds in production. **Dev choice** means it was picked for speed of development, and the *Production* column says what replaces it. Production choices come from [ADR-0012](decisions/0012-production-story.md) and the ADRs it cites.

## Online services (need an API key or the internet)
| Service | What it does | Why this one | Production |
|---|---|---|---|
| **Google Gemini** (`gemini-3.5-flash-lite`, google-genai SDK) | The LLM: picks the tools for each turn and words the answer from their results. It never computes a figure or moves money. | **Dev choice.** It had a free tier when no Anthropic credits were available. It sits behind the engine's LLM interface, so changing provider means a new adapter, with no engine change ([ADR-0002 amendment](decisions/0002-provider-policy.md)). | A paid tier, with Claude as the planned primary and a second provider as fallback through the same interface. The check set (`make evals`) is run against every model or prompt change. |
| **Deepgram** (streaming STT, Nova-3; TTS, Aura) | Speech to text for the caller, and text to speech for the reply, both streaming. The headless voice check also uses it to synthesize test speech. | **Dev choice.** One key covers both, it plugs straight into Pipecat, and it worked in the voice spike. The planned comparisons (Sarvam for STT on Indian English, Cartesia and ElevenLabs for TTS) were not run ([ADR-0003](decisions/0003-voice-architecture.md)). | Two routes, chosen on measured accuracy on Indian-English and Indian-language audio, latency and cost at our volume:<br>- **Self-hosted open models** for STT and TTS on our own GPUs. Voice is the main cost driver, so at volume this can cut cost substantially. It also gives control over models, accents, data residency and tuning. The price is GPU operations and capacity planning.<br>- **A managed vendor**, possibly the same models run as a managed service, as the fallback, or as the primary while volume is low.<br>Either sits behind the same speech-service interface, so the pipeline doesn't change. |
| **GitHub** | Hosts the repo. | Where the submission lives. | CI added: tests, lint and evals on every change. |

Nothing else is online: no hosted database, no vector database, no cloud hosting. Without keys the app still runs: a scripted LLM stands in, and voice is turned off.

## The "database" today: files in the repo
There is no database server. Files in the repo act as the database, read at startup, and everything is validated before the app accepts a request. Each kind of data is read through the adapter or interface a real store would sit behind, so a real database is a **drop-in replacement**: one new class, or a new base URL, with no change to the engine, tools or rules. The full table is in [architecture.md, *Data and state*](architecture.md#data-and-state-today-and-in-production).

| Data | Today (the "database") | Drop-in replacement in production | Swapped behind |
|---|---|---|---|
| Policy clauses and rule parameters (lock-in months, charge %, waiver period) | `packs/*/rules.yaml`: YAML in git, typed, versioned per clause, loaded into the Policy mock | A versioned policy service, or a Postgres table of clauses keyed by ID and version | The Policy adapter. Answers keep citing the clause ID and version. |
| Product configuration: tools, allowed actions, one-time-code rules, prompts, fillers | `packs/*/pack.yaml` | Stays config in git, reviewed and released as versions; a config store when there are many tenants | The pack loader |
| Eval cases | `packs/*/evals.yaml` | Stays in git, run in CI | — |
| Customers, loans, cards, payments (synthetic) | Seed records in the mock services (`src/servicing/mocks/*.py`), served over HTTP | The lender's CRM, loan management, cards and payments systems (their databases, through their APIs) | The adapters in `gateway/adapters/` |
| Service requests (disputes, prepayments, fee reversals) | In memory in the Service Ops mock; lost on restart | The lender's ticketing or service-ops system | The Service Ops adapter, which already sends an idempotency key |
| Conversations | In memory (`InMemorySessionStore`) | **Redis**, with idle expiry | The `SessionStore` interface |
| Audit trail | In memory (`InMemoryAuditLog`) | **Postgres**, append-only | The `AuditLog` interface |

## Local (runs on the machine, in the app process)
### Runtime and API
| Tool | What it does | Why this one | Production |
|---|---|---|---|
| **Python 3.12** | The language for everything: runtime, mocks, tests and bench. | Pipecat and the voice models (onnxruntime) need it, and asyncio suits a service that mostly waits on I/O ([ADR-0004](decisions/0004-stack.md)). | Kept. |
| **uv** | Installs Python and the locked dependencies; `make setup` uses it. | One fast command, and a lockfile so reviewers get the same versions. | Kept, inside the container image build. |
| **FastAPI + Uvicorn** | HTTP and WebSocket server: login, text chat, WebRTC signalling, the dev panel API, the static UI, and the mock systems under `/mock`. | Async, typed, and it has OpenTelemetry built in. It runs in one process with Pipecat. | Kept. A Python process runs one event loop on one CPU core, so production runs **many single-process containers** (one Uvicorn process each) behind a load balancer that handles WebSockets. Scaling is horizontal, on CPU and concurrent conversations.<br>- Sessions move to Redis first, so any process can serve any turn.<br>- TLS ends at the load balancer.<br>- Health checks remove unhealthy processes.<br>- Deploys drain open WebSockets gracefully.<br>The number of processes comes from the load test's **knee**: the number of concurrent conversations at which one process stops gaining throughput, turn latency climbs steeply and answers start coming back partial ([latency.md, *Load*](latency.md#load-concurrent-conversations-in-one-process-make-load)). Each process runs well below its knee, with headroom, and caps its concurrent turns so overload is shed at the load balancer. Choose uvloop or asyncio by measuring on Linux: on macOS, uvloop accepted connections too slowly under load (latency finding 9). |
| **Pydantic, pydantic-settings** | Typed tool arguments and results, pack validation at startup, and settings from env and `.env`. | A bad pack or setting stops startup with a clear list of problems, instead of failing mid-call. | Kept. |
| **httpx** | The gateway's HTTP client to the backend systems, with timeouts, retries and a circuit breaker on top. | Async, with per-request timeouts. | Kept, with mTLS or OAuth to the lender's APIs. |
| **PyYAML** | Reads the workflow packs (`packs/<id>/*.yaml`): tools, rules, actions, prompts and evals per product. | Business behaviour as reviewable config ([ADR-0007](decisions/0007-workflow-pack.md)). | Kept. Packs become versioned releases, gated on their check set. |

### Voice
| Tool | What it does | Why this one | Production |
|---|---|---|---|
| **Pipecat 1.17** | Runs the voice pipeline: audio in, voice detection, end of turn, STT, our engine, TTS, audio out, with interruption (barge-in) handling. | Open source and vendor-neutral, so STT and TTS are swappable services, and it can stream each stage, which lets latency be measured per stage ([ADR-0003](decisions/0003-voice-architecture.md)). | Kept at first, as its own voice tier sized by CPU, with sticky routing per call. Later, an **in-house pipeline** tailored to the product: our own barge-in and turn rules, telephony codecs, per-stage metrics and the self-hosted speech models, without a framework's abstractions in the hot path. The engine already sits behind one bridge (`voice/bridge.py`), so replacing the pipeline doesn't touch the engine, tools or actions. Worth it once voice is the core product and the framework limits latency or control. |
| **SmallWebRTC** (Pipecat transport, on aiortc) | Browser-to-server audio over WebRTC, peer to peer, with no media server. | **Dev choice.** Zero infrastructure, and it works on localhost. | A managed WebRTC media layer for browsers or apps, and a SIP gateway for phone calls. Turn detection is re-measured on narrowband audio. |
| **Silero VAD** | Detects when someone is speaking, locally (ONNX). | Small, fast and free. It drives barge-in and turn start. | Kept. |
| **Smart Turn v3** | A local model that judges whether the caller has finished their sentence, so replies don't cut in mid-thought. | Better than a fixed silence timer. Measured as the largest share of voice CPU. | Kept. Tuned from recorded calls; it sets the size of the voice tier. |

### State, data and identity
| Tool | What it does | Why this one | Production |
|---|---|---|---|
| **In-memory session store** | Conversation history, pending actions, and the active pack per session. | **Dev choice.** Behind a `SessionStore` interface, so no database is needed to run ([ADR-0009](decisions/0009-session-state-and-scale.md)). | Redis: sessions with idle expiry, a per-session lock, and pub/sub for UI events. |
| **In-memory audit log** | Every proposed, confirmed, cancelled or failed action, with the trace ID. | **Dev choice.** Behind an `AuditLog` interface. | Postgres, append-only. |
| **Six mock backend systems** (FastAPI apps: CRM, Loans, Payments, Policy, Service Ops, Cards) | Synthetic customer data and policy clauses, varied latency, and fault injection (slow, flaky, down) from the dev panel. | The assignment allows mocks. Called over real HTTP through the same gateway as production would be, so timeouts and breakers are exercised for real. | The lender's real systems, through the same adapters. Timeouts and breakers tuned per operation from traces. |
| **Signed session cookie** (Starlette sessions, itsdangerous) | A simulated login that binds the customer ID to the session on the server. The model never supplies an identity. | **Dev choice.** Enough to show identity being injected by the server ([ADR-0008](decisions/0008-security-and-guardrails.md)). | A real identity provider (OIDC). |
| **Stub SMS** (shown in the dev panel) | Delivers the one-time code for money-moving actions. | **Dev choice.** It shows the step-up flow without a vendor. | A real OTP or SMS provider. |

### Observability, UI, quality
| Tool | What it does | Why this one | Production |
|---|---|---|---|
| **OpenTelemetry SDK** | One trace per turn: model rounds, tools, backend calls and actions, with log lines tagged by trace ID. An in-process buffer feeds the dev-panel timeline and the bench. | A standard API, so exporting is configuration ([ADR-0010](decisions/0010-observability-and-harness.md)). | Kept. OTLP export to a managed backend, with alerts on first-audio p95, tool errors, breaker opens and number-check drops. |
| **Plain HTML, CSS and JS UI** | Chat, voice controls, cards with sources, the approval flow, and the dev panel. | **Dev choice.** No Node and no build step; FastAPI serves it ([ADR-0004](decisions/0004-stack.md)). | The lender's own app or web frontend, against the same WebSocket and WebRTC API. |
| **Scripted LLM** | A deterministic stand-in for the model. | Tests, the bench and the load test run with no keys, quickly and repeatably ([ADR-0011](decisions/0011-testing-and-packaging.md)). | Tests and CI only. |
| **pytest, pytest-asyncio, ruff, Make** | Tests (unit, integration over the mocks, one end-to-end smoke test), lint and formatting, and one-word commands. | Standard, fast (the full suite takes seconds), and nothing to set up. | Kept, run in CI. |
| **Bench scripts** (`bench/`: numpy, aiortc for a headless voice client) | Latency bench, failure matrix, load ramp, voice timing and CPU; they write `bench/results/`, from which `docs/latency.md` is generated. | Every published number comes from a run, labelled mocked or real. | Kept for regression. Plus a load test against the real backends' staging environments. |
