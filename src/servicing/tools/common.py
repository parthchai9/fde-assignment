"""Helpers shared by tools: sources, and policy lookups that degrade instead of failing."""

from __future__ import annotations

from servicing.gateway.adapters.policy import Clause
from servicing.gateway.core import BackendError
from servicing.tools.base import Source, ToolDeps, ToolStatus


def source(system: str, record: str, as_of: object) -> Source:
    return Source(system=system, record=record, as_of=str(as_of))


def clause_source(clause: Clause) -> Source:
    return Source(
        system="policy",
        record=f"{clause.clause_id} v{clause.version} (synthetic)",
        as_of=clause.fetched_at.isoformat(timespec="seconds"),
        stale=clause.stale,
    )


async def clause_or_none(deps: ToolDeps, rule: str) -> tuple[Clause | None, str | None]:
    """The session pack's clause for a rule type. A policy failure shouldn't sink the whole
    answer: return the gap as a note instead."""
    clause_id = deps.pack.clause_id(rule)
    try:
        return await deps.policy.clause(deps.ctx, clause_id), None
    except BackendError as exc:
        return None, f"Policy system unavailable ({exc.reason}); clause {clause_id} not checked."


def clause_status(*clauses: Clause | None) -> ToolStatus:
    return ToolStatus.OK if all(c is not None and not c.stale for c in clauses) else ToolStatus.DEGRADED


def clause_notes(*pairs: tuple[Clause | None, str | None]) -> list[str]:
    notes = []
    for clause, gap in pairs:
        if gap:
            notes.append(gap)
        elif clause is not None and clause.stale:
            notes.append(
                f"Policy system unavailable; clause {clause.clause_id} is from a copy fetched at "
                f"{clause.fetched_at.isoformat(timespec='seconds')}."
            )
    return notes
