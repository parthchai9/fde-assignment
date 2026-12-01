# FDE Take-Home — Blue Machines (Sr. EM, Forward Deployed Engineering)

I'm building a take-home assignment with you. Blue Machines engineers will read the repo, then run a live session: demo, architecture and latency walkthrough, how-to-productionize, plus a new customer requirement introduced on the spot, possibly with a live code change.

## How we work
1. Discuss before building. No code in src/ until docs/plan.md says "Build phase: started". Throwaway experiments go in spikes/ and are labelled as such.
2. One decision at a time: question -> 2-4 real options -> compare on the criteria below -> recommendation and what would change your mind -> STOP and wait for me.
3. Confirmed decisions become ADRs in docs/decisions/ and get ticked in docs/plan.md. Decisions live in files, not chat, so a fresh session can resume from them.
4. Never invent requirements or facts. Ground truth is docs/source/. Gaps go to "Open questions" in docs/requirements.md with a proposed default.
5. Push back when something costs more than it earns in the time available, or conflicts with the assignment.
6. Never hand-write performance numbers. Latency figures come from a real harness run, labelled mocked vs real providers.

## What reviewers value (from the recruiter)
- Quality of engineering decisions and what is achievable in limited time. Explicitly NOT "an LLM connected to a vector database".
- Deliverables: repo with setup/run instructions; short write-up (architecture, key decisions, trade-offs); latency and performance measurements.
- Code must be clean, modular, and runnable locally, because I may be asked to change it live.

Decision criteria: time-to-build, failure behaviour/reliability, latency, extensibility to an unseen requirement, demo-ability, what it signals about judgment, cost.

## Context
@docs/context.md
@docs/requirements.md
@docs/plan.md
Raw sources (read on demand, do not import): docs/source/

## Design leanings (hypotheses to confirm against the assignment, NOT decisions)
Drawn from how Blue Machines publicly describes its systems (see context.md):
- Composable pipeline: each stage behind a small interface; swapping a provider is config, not code.
- Reliability via routing: timeouts, health checks, fallback/hot-swap, circuit breaker. Failure behaviour should be demoable on purpose.
- Compliance/guardrails as an explicit, testable stage, not just prompt text.
- Per-business behaviour is configuration (prompts, tools, guardrails, providers, language) so one codebase serves many customers.
- Integrations with internal systems sit behind typed tool interfaces, with local stubs.
- Every stage emits timing; latency is measured per stage and end-to-end.
- Runs locally with one command and no paid API keys (fakes/mocks); real providers pluggable via env. (Decided in ADR-0002: tests/bench key-free, live demo needs keys.)
If the assignment is not voice, keep the structure and drop the voice specifics.

## Code standards
- Stack (ADR-0004): Python 3.12, FastAPI + Pipecat in one process, plain HTML/JS UI served by FastAPI (no Node), uv, pydantic-settings, pytest, ruff.
- Small modules, narrow public surfaces; a new requirement should touch one or two files. Composition and dependency injection over inheritance/globals.
- Typed settings from env; no secrets in repo; keep .env.example current.
- Tests: fast unit tests for pipeline core and fallback logic using fakes, plus one end-to-end smoke test.
- Explicit error handling with context in logs; comments explain why; no dead code.

## Commands
make setup | make run | make dev | make test | make smoke | make lint (bench, bench-real, load: later phases)

## Slash commands
/kickoff | /decide <topic> | /curveball <requirement> | /measure | /writeup

## Git
Small focused commits. Never commit docs/source/, .env, or audio/recordings.
