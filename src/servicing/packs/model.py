"""What a workflow pack folder contains, as validated models (ADR-0007).

A pack is three YAML files. They hold references (tool, action and rule-type names) and values
(instructions, clause text and parameters, phrases); all logic stays in typed Python.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from servicing.tools.base import PackPolicy, ToolRegistry

ID = r"^[a-z][a-z0-9_]*$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActionConfig(Strict):
    otp: bool  # a one-time code as well as confirmation (for actions that move money)


class PackConfig(Strict):
    """pack.yaml"""

    id: str = Field(pattern=ID)
    title: str  # shown in the product switcher
    products: list[str] = Field(min_length=1)  # CRM product types this pack serves
    greeting: str  # first words on a voice call
    instructions: str  # added to the runtime's system prompt
    tools: list[str] = Field(min_length=1)  # from the shared tool catalog
    actions: dict[str, ActionConfig] = {}  # actions the customer may take here
    fillers: dict[str, str] = {}  # tool -> phrase spoken while that (slow) tool runs, on voice
    suggestions: list[str] = []  # starter questions in the UI


class ClauseConfig(Strict):
    id: str
    rule: str  # a rule type from servicing.rules.registry
    title: str
    text: str
    params: dict[str, Any] = {}
    effective_from: date
    version: str


class RulesFile(Strict):
    """rules.yaml: the pack's policy clauses. Seeded into the Policy system (ADR-0007)."""

    synthetic: Literal[True]  # every value is made up for the demo; the file must say so
    clauses: list[ClauseConfig]


class EvalCase(Strict):
    id: str
    customer: str
    turns: list[str] = Field(min_length=1)  # earlier turns set up context; the last one is checked
    expect_tools: list[str]  # tools the last turn must call; extra reads pass, extra proposals fail
    expect_figures: list[str] = []  # strings the last reply must contain, e.g. "₹25,01,964"


class EvalsFile(Strict):
    """evals.yaml: questions with the tools and figures each must produce (ADR-0005, item 7)."""

    cases: list[EvalCase] = Field(min_length=1)


@dataclass(frozen=True)
class Pack:
    """A loaded, validated pack: its config plus the runtime objects built from it."""

    config: PackConfig
    registry: ToolRegistry  # only the tools this pack enables
    policy: PackPolicy
    clauses: list[ClauseConfig]
    evals: list[EvalCase]

    @property
    def id(self) -> str:
        return self.config.id

    def view(self) -> dict:
        """What the UI needs to know about a pack."""
        return {"id": self.id, "title": self.config.title, "suggestions": self.config.suggestions}
