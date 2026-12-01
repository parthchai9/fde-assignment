"""Helpers shared by tools: sources, policy lookups that degrade instead of failing, and the
one-time-code step of a proposal."""

from __future__ import annotations

from dataclasses import dataclass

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


@dataclass(frozen=True)
class CodeStep:
    """Whether a proposed action needs a one-time code (the pack decides, ADR-0007), and where the
    code goes. Every proposing tool uses this, so turning the code on for an action is config only."""

    required: bool
    mobile_last4: str | None = None

    @property
    def prompt(self) -> str:
        return f" I'll then send a code to your mobile ending {self.mobile_last4}." if self.required else ""

    @property
    def rows(self) -> list[list[str]]:
        return [["Verification", f"Code to mobile ending {self.mobile_last4}"]] if self.required else []


async def code_step(deps: ToolDeps, action: str) -> CodeStep:
    """Looks up the registered mobile only when the pack requires a code for this action. If the
    CRM is down the proposal fails: an action that needs a code can't go ahead without one."""
    if not deps.pack.requires_otp(action):
        return CodeStep(False)
    return CodeStep(True, (await deps.crm.profile(deps.ctx)).mobile_last4)
