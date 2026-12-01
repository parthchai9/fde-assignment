# FDE Take-Home — Blue Machines
Status: walking skeleton. Text J1 runs end to end with a scripted LLM. Voice, actions, resilience, packs and measurement are still to come (see [docs/plan.md](docs/plan.md)).

## Setup
Needs [uv](https://docs.astral.sh/uv/) (`brew install uv`). It installs Python 3.12 and all dependencies.
```
make setup
```

## Run
```
make run          # http://127.0.0.1:8000
make dev          # same, reloads on code changes
```
Sign in as a synthetic customer and ask, for example: *"My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?"* Then follow up with *"What about reducing the EMI instead?"*

**Keys.** None are needed yet. Without keys the app runs in **scripted mode**, which the UI shows with a banner:
- replies are routed by keyword;
- tools, backend calls and every figure are real code.

Claude (`ANTHROPIC_API_KEY`) and voice (`DEEPGRAM_API_KEY`) are wired in later phases; see `.env.example`.

## Test
```
make test         # all tests, key-free
make smoke        # end-to-end smoke test only
make lint
```

## Layout
- `src/servicing/runtime/`: engine (tool loop), LLM interface, scripted LLM, sessions.
- `src/servicing/tools/`: typed tools with sourced results; figures come from `finance.py`.
- `src/servicing/gateway/`: the single path for backend calls, plus typed adapters.
- `src/servicing/mocks/`: mock backend systems as HTTP services (synthetic data).
- `src/servicing/web/`: FastAPI app and the static UI.
- `spikes/`: throwaway experiments, labelled as such.

## Architecture and decisions
- [Architecture](docs/architecture.md)
- [Decision log](docs/decisions/README.md)

## Latency
See [docs/latency.md](docs/latency.md).
