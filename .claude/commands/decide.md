---
description: Work through one architectural decision with options and trade-offs; write an ADR once I confirm
argument-hint: <decision topic, e.g. "provider failover strategy">
---
Decision topic: $ARGUMENTS
1. Restate the question and the constraints that matter (from docs/requirements.md and docs/source/).
2. Give 2-4 genuinely different options. For each: how it works, build cost, how it fails, how it copes with an unseen customer requirement.
3. Compare them in a compact table using the decision criteria in CLAUDE.md.
4. Recommend one, say why, and say what would change your mind.
5. STOP. Wait for me to confirm or push back. No ADR and no code yet.
After I confirm: create docs/decisions/NNNN-<slug>.md from the template (next free number), update the index in docs/decisions/README.md, and tick the item in docs/plan.md.
