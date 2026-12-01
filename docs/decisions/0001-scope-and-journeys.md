# ADR-0001: Scope and journeys
Status: accepted    Date: 2026-12-01

## Context
We need at least 3 meaningful customer journeys (A§3 Ch1). Questions have to combine account data, policy rules, calculations, earlier-turn context and several systems (A§3 Ch2). The demo needs at least one meaningful action (A§3 Ch4), and a second workflow has to reuse a platform capability "without rebuilding it from scratch" (A§3 Ch5). The build budget is about 3 days (A§5). Every later decision depends on this one: which mock systems exist, which calculators and rules, how much authorization, the demo script, and where the live curveball is likely to land.

## Options considered
| Option | Pros | Cons |
|--------|------|------|
| A. Three deep loan journeys + thin credit-card workflow (new Cards system) | Reuse is proven over a new backend; the "new system, rules, pack" path that curveballs exercise is already tested; covers all Ch2 questions | Cards adds about 0.5 day; it is the first thing to slip |
| B. Same loan journeys + collections workflow | Cheapest; collections is a Blue Machines business line | Reuse runs over the same loan data, so it is easy to challenge; the new-backend path is never tested |
| C. Breadth: 5 journeys, config-only second workflow | Maps one-to-one onto the Ch2 example questions | Each journey is shallow; voice and failure handling are thin; signals coverage over judgment |

## Decision
**Option A.**

Loan servicing (primary):
- **J1 Explain and simulate.** "Why did my EMI go up?" uses the rate-reset history from Loan Management plus the floating-rate policy clause. "What if I prepay ₹50,000?" runs a deterministic calculator that compares reducing the EMI with reducing the tenure. This journey is also the primary voice script: the A§2 B dialogue, with an interruption and a change of intent.
- **J2 Failed payments → dispute.** Lists failed payments in the last 6 months from Payments, explains the reasons and bounce charges from policy, then raises a dispute or waiver ticket in Service Ops. This is the action: confirmation step plus idempotency key.
- **J3 Options and foreclosure → prepayment request.** Checks foreclosure eligibility against lock-in and penalty rules and answers "What are my options?" across systems. Then it starts a part-prepayment request, a money-moving action with confirmation plus a stub OTP.

Second workflow (proves reuse):
- **Credit-card servicing.** "Why is my bill higher?" followed by a late-fee reversal request. It adds one new mock system (Cards), a rules file and a workflow pack. It reuses CRM, Payments, Service Ops, the tool gateway, the orchestrator, voice and the UI.

Scope cuts confirmed (from requirements.md):
- no telephony/IVR, browser voice only
- no vector DB by default
- no real IdP
- English only
- no workflow-authoring UI
- no scale infrastructure beyond a design note and a load test
- one LLM provider plus one fallback

Policy values (lock-in, bounce charges, penalty rates) are synthetic. The data labels them as such and never presents them as real regulation.

## Trade-offs accepted
- Depth over breadth: about 5 demo paths across two products, not a full servicing catalogue.
- Cards costs about 0.5 day (an estimate, not measured), time that could otherwise go into polishing the loan journeys.
- The collections angle (a Blue Machines business line) is not demonstrated.

## What would change this decision
- Signal that reviewers focus on collections: switch the second workflow to collections, but still add a small new backend so reuse is proven over new integration.
- Build time drops below about 2.5 days: keep J1–J3 and make the cards workflow read-only (the bill explanation only).

## Production note (what I'd do with more time)
- Add collections and insurance packs on the same capability.
- Add a workflow-authoring UI and versioned rule management with approval.
- Run real policy content through a compliance review.
