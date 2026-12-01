"""Tool contract: typed arguments in, a sourced result out (ADR-0005).

Tools never take a customer ID argument; the runtime supplies identity through ToolDeps
(ADR-0008). Tools live in one shared catalog; a workflow pack enables some of them and supplies
the policy clauses and action settings they read (ADR-0007).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from servicing.gateway.adapters.cards import CardsAdapter
from servicing.gateway.adapters.crm import CrmAdapter
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.payments import PaymentsAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.core import CallContext


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    account_id: str  # the loan or card it acts on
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
class PackPolicy:
    """What tools read from the session's workflow pack (ADR-0007): which policy clause applies
    for each rule type, and which actions need a one-time code as well as confirmation."""

    clauses: Mapping[str, str]  # rule type -> clause ID
    otp_actions: frozenset[str]

    def clause_id(self, rule: str) -> str:
        return self.clauses[rule]

    def requires_otp(self, action: str) -> bool:
        return action in self.otp_actions


@dataclass(frozen=True)
class ToolDeps:
    """What a tool may use. Identity comes from the session, not from the model."""

    ctx: CallContext  # customer identity and the turn's deadline
    pack: PackPolicy
    loans: LoansAdapter
    policy: PolicyAdapter
    crm: CrmAdapter
    payments: PaymentsAdapter
    serviceops: ServiceOpsAdapter
    cards: CardsAdapter


ToolFn = Callable[[Any, ToolDeps], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: ToolFn
    # Checked when a pack enables the tool: the rule types it reads (the pack must define a
    # clause for each) and the actions it can propose (the pack must allow each).
    rules: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()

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
