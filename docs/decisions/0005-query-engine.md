# ADR-0005: Query engine
Status: accepted    Date: 2026-12-01

## Context
- Answers draw on account data, policies, rules, calculations, the latest transactions and earlier turns, often all at once (A§2 A, A§3 Ch2). The example question combines "why did my EMI go up" with a ₹50,000 prepayment simulation.
- Answers must be precise, explainable and specific to the customer (A§2 A, A§4). Not "generic responses generated from documents", and not "an LLM connected to a vector database" (A§6).
- The design has to balance correctness, response time, flexibility and extensibility (A§3 Ch2).
- Journeys (ADR-0001): J1 explain the EMI and simulate a prepayment; J2 failed payments, then a dispute; J3 options and foreclosure, then a prepayment request. A credit-card workflow reuses the engine.
- Text and voice share one engine, which streams into TTS (ADR-0003). Claude is the LLM, with a scripted fake for key-free tests (ADR-0002).
- Ruled out as the core: document RAG. Policy rules such as lock-in, penalties and charges are conditions to evaluate, not passages to retrieve.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Claude tool-calling loop over typed, deterministic tools (read tools, calculators, policy-rule evaluators) | Handles free-form, compound and changed-intent questions; a new requirement means a new tool or rule, with no orchestration change; loop proven in the voice spike | Model may skip or mis-pick a tool or restate a number wrongly; chained questions need several LLM round trips |
| B. Intent router + coded journey handlers; LLM only classifies and phrases | Most deterministic and auditable; fewest tokens | Compound and open questions need hand-written combinations; off-script answers fail; every new journey is new code |
| C. Plan-then-execute (LLM emits a dependency plan, executor runs it, LLM writes the answer) | Explicit plan trace; maximum parallelism | Extra planning call every turn; can't react to intermediate results without re-planning; most build effort |

## Decision
**Option A, hardened.** If accuracy measured against real Claude is not close to perfect, add forced paths for money questions (see the last section).

1. **Facts only come from tools.**
   - Calculators (EMI, prepayment, foreclosure) and policy-rule evaluators are pure functions with unit tests.
   - Policy is a versioned rules file. Each rule has a clause ID and clause text for citing, and synthetic values are labelled as such (ADR-0001).
   - The LLM picks tools and explains results. It never computes figures.
2. **Every result carries its sources.**
   - Every tool returns its data together with its sources: system and record ID, as-of time, clause IDs and the formula used.
   - Each turn collects the sources behind its answer. The UI renders cards from tool outputs, not LLM text, each with a "why" view.
3. **Number-grounding check.**
   - Before each sentence goes to the UI or TTS, every figure in it must match a value from that turn's tool outputs, after normalisation.
   - A sentence that fails is dropped and logged as a grounding violation, and the card still shows the correct figure.
   - The LLM writes numbers as digits, and TTS handles verbalisation.
   - Added latency is expected to be negligible, because TTS already receives sentence by sentence. To be measured.
4. **Context.**
   - Claude's message history for each session, including tool results, trimmed by turn count.
   - A small typed session state: customer ID, any pending action awaiting confirmation, and the last scenario, so follow-ups like "what about reducing the EMI instead?" work.
   - Independent tool calls run in parallel. Prompt caching covers the system prompt and tool definitions.
5. **Identity.** The server injects the customer ID into tool calls. It is never a parameter the LLM supplies. Details are in decision 8.
6. **Actions.** A tool can only propose an action. It runs only after the customer confirms on a later turn. Idempotency and the backend side are covered in decision 6, authorization and audit in decision 8.
7. **Tool-selection check.**
   - A small set of scripted questions, each with the expected tools and the expected figures.
   - It runs against real Claude when there's a key. With no key, it runs against the scripted fake, and only proves the harness works.
   - It reports tool-selection accuracy and grounding violations. Those numbers drive the forced-path trigger below.

## Amendment (2026-12-01, build)
How the number-grounding check (item 3) and the check set (item 7) work in the build:
- **Where it runs.** In the engine, on the model's text only. Templated text (confirmation questions, action outcomes) comes from code, so it is not checked. Text is released a sentence at a time, and a sentence is released only if every figure in it is grounded. Voice already speaks sentence by sentence, so this adds no wait before speech beyond the first full sentence. Still to be measured.
- **What counts as grounded.** A figure is grounded if it matches a value the conversation's tools returned. That means the whole conversation, not only the current turn, because follow-ups refer back to earlier figures. Values come from tool data, card cells, notes, the numbers inside returned text, and counts of returned items ("2 failed payments"). Numbers the customer said also count ("the last 6 months").
- **Normalisation.**
  - Indian grouping and lakh or crore words: ₹24,85,000, 24.85 lakh and 2485000 are the same figure.
  - Dates are compared as dates.
  - Identifiers such as HL-20931, PP-1 or SR-10001 are not figures.
  - An amount of ₹100 or more may be rounded to the rupee. Smaller values (rates, months, counts) must match exactly, so 9% doesn't pass for 9.25%.
- **On failure.** The sentence is dropped and logged as a violation, which the dev panel shows. Conversation history keeps only what the customer got. If every sentence is dropped, the customer is told the figures are on the cards.
- **Tuning from the first real-model runs (Gemini).** It found:
  - **A real error, caught:** a wrong due date.
  - **False alarms, now fixed:**
    - Markdown list numbers ("1.") were read as figures. Numbering at the start of a line is now ignored.
    - Whole-rupee amounts written by cutting off the paise rather than rounding (₹1,44,173 for 1,44,173.62) were rejected. Any whole-rupee figure within ₹1 is now accepted, for amounts of ₹100 or more.
  - **A gap, now closed:** figures written as words ("two days late", "twelve months") went unchecked. Number words from two upward are now checked. "One" is left out because it is too often not a figure.
  - **A total the model computed itself** (fee plus GST): the tool now returns it.
  - **Prompt:** replies are now asked to be plain sentences, because markdown showed as raw asterisks and is wrong for speech.
- **Check-set rules.** All expected tools must be called. Extra read calls pass, but an extra `propose_` call fails: the model tried to start an action the question didn't call for. Expected figures are compared by value, with the same normalisation as the check. Two card cases expected figures their question didn't ask for, and were corrected after review.
- **Check set.** It lives in each pack's `evals.yaml`, so a new workflow brings its own. `make evals` reports tool selection, missing figures and grounding violations, labelled with the LLM used. With the scripted LLM, 13 of 13 cases pass with 0 violations (from a run). That proves the harness and the journeys, not model accuracy. The real-Claude run is still to come.

## Trade-offs accepted
- More tokens and LLM round trips than a router, especially on chained questions. Mitigated by parallel tool calls and prompt caching, and accepted for the flexibility.
- The grounding check can drop a correct sentence whose number format it fails to normalise. The figure is still on the card. We tune normalisation on the check set.
- Model behaviour is non-deterministic. Correctness rests on the deterministic tools, the grounding check and the check set, not on the prompt.

## What would change this decision
- **Forced paths for money questions (pre-agreed fallback).** Trigger: the check set against real Claude shows tool-selection accuracy below near-perfect on money questions, or repeated grounding violations.
  - Money questions are prepayment, foreclosure, EMI and charges.
  - In that case, a lightweight detector sends them straight to the calculator or rule tool before the LLM, and the LLM only explains the result. Everything else stays on option A.
  - The tools stay the same, so this adds a path rather than replacing the loop.
- Measured latency on chained questions is too slow for voice. Then pre-fetch likely reads at the start of a turn (loan summary, recent payments). For the heaviest questions, use C-style planning.

## Production note (what I'd do with more time)
- A larger evaluation set built from real transcripts, run in CI against each model and prompt change, with accuracy thresholds.
- Policy rules authored and versioned by the business, with an effective-date field and review workflow, and a per-answer audit record linking each figure to its rule version.
- Model routing by question type: a smaller model for simple lookups, a larger one for compound questions, chosen on measured accuracy and latency.
