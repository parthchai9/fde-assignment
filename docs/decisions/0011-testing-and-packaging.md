# ADR-0011: Testing, mocks, packaging and local run
Status: accepted    Date: 2026-12-01

## Context
- "Source code: a repository with instructions to run the solution" (A§5 #6).
- The live requirement may need "a code change" (A§6), so tests must be fast enough to run in the middle of the review.
- CLAUDE.md asks for:
  - fast unit tests with fakes for the core and fallback logic, plus one end-to-end smoke test;
  - small modules and typed settings;
  - a current `.env.example`;
  - `make setup | run | test | bench`.
- Already decided:
  - key-free tests and bench (ADR-0002);
  - Python 3.12, uv, FastAPI and Pipecat in one process, no Node (ADR-0004);
  - HTTP mocks tested through the ASGI transport, with seeded fault profiles (ADR-0006);
  - packs validated at startup, each with its test question set (ADR-0007);
  - a test suite any session store must pass (ADR-0009);
  - bench, load and voice CPU targets (ADR-0010).
- Resolves requirements.md open question 7: local only, docker compose optional.
- From the spike: onnxruntime limits the Python version (3.12 pinned), and SmallWebRTC voice needs UDP/ICE between the browser and the server.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Test pyramid with our own fakes (unit, integration over ASGI mocks with the scripted LLM, voice pipeline with fake STT/TTS, one smoke test); uv + Makefile; CI; no Docker | Deterministic, seeded; edit-to-test loop in seconds (target); voice networking stays on the host where the spike proved it | Reviewer needs uv; host-platform differences (onnxruntime wheels) |
| B. A plus Docker compose as the main run path | Reproducible environment | +~½ day (estimate); WebRTC from a container on macOS needs host networking or UDP/ICE setup; slower live-edit loop |
| C. Record-and-replay of real provider traffic instead of fakes | Realistic responses | Needs keys to record; any prompt, tool or pack change invalidates recordings, which is exactly what a live change does |

## Decision
**Option A.**

**Test layers**
- **Unit:**
  - calculators and rule types, including property-based tests with Hypothesis for the calculators;
  - the gateway's retry, breaker and deadline logic, with a fake clock;
  - the action sequence;
  - the number-grounding check and personal-data masking;
  - pack validation;
  - the session-store test suite.
- **Integration:** engine, gateway and HTTP mocks over ASGI, driven by the scripted LLM. Covers:
  - J1–J3 and the card journey;
  - the `down`, `slow` and `flaky` profiles;
  - idempotent replay;
  - the structural attack cases (another customer's data, actions without confirmation).
- **Voice pipeline:** the Pipecat pipeline with fake STT and TTS. Checks that barge-in cancels the turn, the echo guard holds, and fillers are sent before slow tools.
- **Smoke:** start the app, run J1 over the text WebSocket, and check the cards and the trace file.
- **Key-gated:** tests needing real providers are marked `real` and skipped without keys. That covers the real-Claude test question set and attack set (ADR-0005, 0008).
- **CI:** GitHub Actions runs ruff, the tests and the mocked bench.

**Repo layout**
```
src/servicing/
  runtime/     engine, sessions, actions, grounding, guardrails
  gateway/     resilience, fault injection, adapters/
  mocks/       crm, loans, payments, policy, serviceops, cards (FastAPI apps)
  packs/       loans/, cards/  (pack.yaml, rules.yaml, evals.yaml)
  tools/ rules/  registries + implementations
  voice/       Pipecat pipeline, engine adapter, echo guard
  web/         FastAPI app, static UI
  telemetry/   OTel setup, exporter
  settings.py  typed config (pydantic-settings)
tests/  unit/ integration/ smoke/
bench/  scripts, results/, latency.md generator
```

**Run**
- Make targets:
  - `make setup`
  - `make run`
  - `make dev` (reloads on edits)
  - `make test`
  - `make smoke`
  - `make bench`
  - `make bench-real`
  - `make load`
- Dependencies are locked in `uv.lock`, and Python is pinned by `.python-version`.
- With no keys, `make run` starts in scripted mode, with a banner in the UI, and text works.
- Voice needs `DEEPGRAM_API_KEY`. Setting `ANTHROPIC_API_KEY` switches from the scripted LLM to Claude.
- The README states exactly what works with which keys.

## Trade-offs accepted
- Reviewers need uv installed (one documented command). There is no container path for voice.
- The scripted LLM is not real Claude. Tests prove the platform logic, and only key-gated runs prove model behaviour.
- The test speed target is a goal until `make test` is timed.

## What would change this decision
- If reviewers ask for a container, or a machine can't install the pinned stack, add docker compose for the text, API and bench path, and keep voice on the host.
- If the scripted LLM drifts too far from real Claude behaviour, add a small set of key-gated contract tests against the real model, not recordings.

## Production note (what I'd do with more time)
- Container images for each tier (API and engine, voice), with media networking handled by a TURN server or a managed WebRTC/SIP edge.
- CI gates: tests, the pack test sets against the real model on a schedule, the mocked bench against a regression budget, and dependency and secret scanning.
- Preview environments for each pull request, with the dev panel's fault injection for manual QA.
