# ADR-0004: Stack
Status: accepted    Date: 2026-12-01

## Context
- ADR-0003 chose Pipecat, so the backend is Python. This ADR covers the rest: server framework, process layout, frontend and tooling.
- One web app with text and live voice that feels like an enterprise product, not disconnected API calls (A§3 Ch1, A§4).
- It must run locally from the repo and be changeable live in the review (A§5 #6, A§6). The live requirement will most likely land in the engine, workflow config or rules, not the UI.
- About 3 days of build. Engine, integrations and reuse are what get graded.
- Verified in the voice spike: Pipecat's runner is built on FastAPI, and its WebRTC signalling is a plain `SmallWebRTCRequestHandler` behind `POST /api/offer`. Our own FastAPI app can host it.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. One Python process: FastAPI + Pipecat, plain HTML/JS frontend served by FastAPI | No Node toolchain; one-process `make run`; live changes stay in Python; ~½ day UI (estimate) | Plainer look; hand-written JS can get messy if the UI grows; Pipecat JS client without a bundler is unverified |
| B. FastAPI + Pipecat backend, React + Vite + TypeScript frontend | Most polished; component model for rich UI | ~1 day UI (estimate); second language and toolchain; more reviewer setup; live UI change touches TypeScript |
| C. Python UI framework (Streamlit, Gradio, Reflex) | Fastest text chat | Rerun model fights streaming and WebRTC barge-in; voice needs a side page; reads as a prototype |

## Decision
**Option A.**
- **Server.** One FastAPI app (uvicorn). It hosts:
  - the text chat WebSocket,
  - Pipecat's SmallWebRTC offer endpoint for voice,
  - the static UI.
  Text and voice use the same engine and session store in-process.
- **Frontend.** One page: chat panel, mic button and answer cards (EMI table, payment list, action confirmation). Plain HTML, CSS and JS with no build step. Voice uses Pipecat's JS client, vendored as a single file if it can't load as an ES module.
- **Tooling.**
  - Python 3.12, pinned to match the voice spike. onnxruntime (Silero/smart-turn) has no wheels for 3.15, the version uv picked by default.
  - uv for environments.
  - pydantic and pydantic-settings for typed models and env config.
  - pytest for tests and ruff for lint and format.
  - A Makefile with `setup / run / test / bench`.
- **Not decided here:** whether mock backends run in-process or as separate HTTP services. That's decision 6.

## Amendment (2026-12-01, build)
Voice in the browser uses the plain WebRTC API (`RTCPeerConnection`, about 60 lines in `app.js`) against our `/api/voice/offer` endpoint, not Pipecat's JS client. That removes the bundler risk named above. Transcripts and cards for voice turns travel over the same chat WebSocket as text turns, so Pipecat's RTVI client protocol is switched off.

## Trade-offs accepted
- The UI is less polished than a React app. Product feel comes from answer cards, the confirmation flow and careful CSS.
- Hand-written JS is acceptable for one page. It would not scale to a multi-screen app.
- A single process is a local-run convenience. The production split is covered in decision 9 and the production note.

## What would change this decision
- The Pipecat JS client needs a bundler and vendoring one file fails. Then use a minimal Vite build, with the output committed so reviewers don't need Node.
- The curveball or the reviewers turn out to weigh UI polish heavily. Then use option B.

## Production note (what I'd do with more time)
- Split the media/voice workers from the API and engine tier, so each scales separately. Voice is CPU-bound for VAD and turn detection and holds long-lived connections.
- A typed frontend (TypeScript) once there is more than one screen.
- A container image and a CI pipeline running lint, tests and the mocked bench.
