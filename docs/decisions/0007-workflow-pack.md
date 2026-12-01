# ADR-0007: Reusable capability and workflow pack
Status: accepted    Date: 2026-12-01

## Context
- Problem D: each use case currently gets "separate integrations, business logic, customer interfaces, and operational monitoring". The customer wants no "individually hardcoded AI assistants". It wants a platform where new use cases "reuse underlying intelligence, integration, context, and execution capabilities" (A§2 D).
- Challenge 5 asks for at least one reusable capability that "would materially reduce the work required to launch a second enterprise use case". A second workflow must use it "without rebuilding it from scratch", and the emphasis is on "architecture and practical extensibility", not a roadmap (A§3 Ch5).
- The second workflow is credit-card servicing: "why is my bill higher?", then a late-fee reversal request. It adds a Cards mock and reuses CRM, Payments and Service Ops (ADR-0001).
- Already reusable by design:
  - the engine: tools, sources, the number-grounding check and confirmation (ADR-0005);
  - the gateway (ADR-0006);
  - the voice path (ADR-0003);
  - the UI (ADR-0004).
- The live requirement will probably land here (inference). A new requirement should touch one or two files (CLAUDE.md).

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Declarative manifest (`pack.yaml`, `rules.yaml`, `evals.yaml`) referencing typed Python tools and rule types from a shared registry | Value changes are config; new logic is one function plus one line; validated at startup; clear platform/workflow boundary | ~½ day for loader, registry and validator (estimate); risk of YAML growing logic |
| B. Code-first packs (a Python module implementing a `WorkflowPack` interface) | Cheapest; type-checked | Every change is code; the boundary is convention only; weaker answer to Problem D |
| C. Fully generic config: generic HTTP tools, expression rule engine, formula calculators | No new Python for simple workflows | ≥1 day (estimate); worse LLM tool choice; correctness and security risk in expression evaluation; reads as a platform roadmap |

## Decision
**Option A.** The reusable capability is a **servicing runtime**, and each **workflow pack** configures it.

1. **The runtime (fixed, shared).**
   - Engine and number-grounding check.
   - Gateway with resilience and fault injection.
   - Sessions with confirmation, idempotency and audit.
   - Voice pipeline.
   - Generic UI cards.
   - Telemetry.
   A pack can choose from and parameterise these. It cannot change orchestration, the gateway, confirmation or audit behaviour.
2. **A pack is a folder.**
   - `pack.yaml`:
     - ID and products;
     - persona and instructions;
     - enabled tools, by registry name;
     - which actions need confirmation, or confirmation plus an OTP;
     - voice settings: filler phrases and voice ID;
     - gateway overrides: timeouts and retry settings;
     - which card kind shows each tool's result.
   - `rules.yaml`: clause ID, clause text, rule type, parameters and effective date. Values are synthetic and labelled as such (ADR-0001).
   - `evals.yaml`: test questions with expected tools and figures (ADR-0005, item 7).
3. **Logic stays in code.** Tools, adapters and rule types are typed Python, registered by name in shared modules. YAML holds only references and parameters. Rule type `lock_in_penalty` is a function; its lock-in months, penalty rate and clause text live in `rules.yaml`.
4. **Validation.** Packs are pydantic models, validated at startup. Unknown tool, rule or card names, or bad parameters, stop the start with a clear error.
5. **Generic cards.** The UI renders a fixed set of card kinds: key-value, table, timeline, confirmation and evidence. Packs map tool outputs onto them, so a new workflow needs no frontend code.
6. **One active pack per session.**
   - It is chosen from the customer's products or a UI entry point.
   - Switching product keeps the session's identity and history and swaps the pack.
   - Packs are not merged, because a large combined tool list hurts tool selection.
7. **Proving reuse: the cards pack.**
   - It adds:
     - the Cards mock and adapter;
     - two or three tools: statement, fees, and the fee-reversal action;
     - one new rule type, a waiver once per period;
     - its three YAML files.
   - It reuses everything else, including the CRM, Payments and Service Ops tools.
   - The write-up reports the size of that addition from git (files and lines), never estimated.

## Trade-offs accepted
- About half a day for the loader, registry and validation, instead of hard-wiring packs in code.
- YAML is less refactor-friendly than Python. Startup validation and keeping logic out of YAML limit the damage.
- One pack per session cannot answer a single question that spans both products, such as "my loan EMI and my card bill together". The customer switches packs instead.

## What would change this decision
- **Time pressure.** Use option B with the same folder layout, Python in place of YAML. Moving to A later is mechanical.
- **A requirement for business users to configure workflows without engineers.** Add generic read tools for simple lookups inside A. Calculators and actions stay as typed code.
- **Evidence that customers often mix products in one conversation.** Compose packs per session, with namespaced tools and a product router.

## Production note (what I'd do with more time)
- Version packs and store them outside the code, with review and staged rollout: draft, then canary, then live. Pin each conversation to a pack version for audit.
- Make passing a pack's eval set a deployment requirement.
- Configure packs per tenant, so one codebase serves several businesses. This is an inference from Blue Machines' multi-business rollout, not a stated fact.
- A small authoring UI for parameters and clause text only. Logic stays in code review.
