"""Tool contract: typed arguments in, a sourced result out (ADR-0005).

Tools never take a customer ID argument; the runtime supplies identity through ToolDeps
(ADR-0008).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

from servicing.gateway.adapters.crm import CrmAdapter
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.payments import PaymentsAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.core import CallContext


class Source(BaseModel):
    system: str  # e.g. "loans", or "calculator" for derived figures
    record: str  # record ID, clause ID and version, or the formula used
    as_of: str | None = None
    stale: bool = False  # served from the last good copy because the system was unavailable


class Card(BaseModel):
    """Generic UI card; packs map tool output to one of these kinds (ADR-0007)."""

    kind: Literal["kv", "table", "confirm"]
    title: str
    columns: list[str] = []
    rows: list[list[str]]


class ToolStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"  # answered, but part of it is missing or from a cached copy (see notes)
    UNAVAILABLE = "unavailable"


class Proposal(BaseModel):
    """An action awaiting the customer's approval (ADR-0008).

    Built by tool code from typed fields, never by the model, so the confirmation the customer
    sees and hears is exactly what runs. Only the runtime's action flow can execute it.
    """

    action: str  # an ActionSpec name
    loan_id: str
    params: dict[str, Any]  # sent to Service Operations as they are
    title: str
    rows: list[list[str]]
    prompt: str  # the question put to the customer, on screen and spoken
    requires_otp: bool
    otp_to: str | None = None  # last digits of the registered mobile


class ToolResult(BaseModel):
    status: ToolStatus
    data: dict[str, Any] = {}
    sources: list[Source] = []
    card: Card | None = None
    error: str | None = None
    notes: list[str] = []  # what couldn't be checked, for partial answers
    proposal: Proposal | None = None


@dataclass(frozen=True)
class ToolDeps:
    """What a tool may use. Identity comes from the session, not from the model."""

    ctx: CallContext  # customer identity and the turn's deadline
    loans: LoansAdapter
    policy: PolicyAdapter
    crm: CrmAdapter
    payments: PaymentsAdapter
    serviceops: ServiceOpsAdapter


ToolFn = Callable[[Any, ToolDeps], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: ToolFn
    # Spoken before the tool runs when nothing has been said yet this turn (voice only).
    # Set for tools that are slow enough to leave silence. Moves to pack config (ADR-0007).
    filler: str | None = None

    def input_schema(self) -> dict:
        return self.args_model.model_json_schema()


class ToolRegistry:
    def __init__(self, specs: Iterable[ToolSpec] = ()):
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"duplicate tool name: {spec.name}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())
