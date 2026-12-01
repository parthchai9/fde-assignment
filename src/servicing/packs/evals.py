"""Runs a pack's evals.yaml through the real runtime (engine, tools, gateway, mock systems) and
checks tool selection, figures and grounding (ADR-0005, item 7).

With the scripted LLM this proves the harness and the journeys; with a real model it measures
tool-selection accuracy and grounding violations. Results are labelled with the LLM used.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx

from servicing import assembly
from servicing.gateway.core import Gateway
from servicing.mocks.faults import FaultInjector
from servicing.packs.model import EvalCase, Pack
from servicing.runtime.actions import ActionFlow
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.engine import GroundingViolation, TextOut, ToolStarted
from servicing.runtime.llm import LLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.tools.actions import ACTIONS


@dataclass
class CaseResult:
    pack: str
    case: EvalCase
    tools: list[str] = field(default_factory=list)  # called in the last turn
    reply: str = ""
    violations: list[str] = field(default_factory=list)  # sentences dropped by the grounding check
    missing_figures: list[str] = field(default_factory=list)

    @property
    def tools_ok(self) -> bool:
        return set(self.tools) == set(self.case.expect_tools)

    @property
    def ok(self) -> bool:
        return self.tools_ok and not self.missing_figures and not self.violations


async def run_case(runner: TurnRunner, store: InMemorySessionStore, pack: str, case: EvalCase) -> CaseResult:
    session = await store.create(case.customer, pack)
    result = CaseResult(pack, case)
    for turn in case.turns:
        result = CaseResult(pack, case)  # only the last turn is checked; earlier ones set context
        text = []
        async for ev in runner.run(session.id, turn, "text"):
            if isinstance(ev, ToolStarted):
                result.tools.append(ev.name)
            elif isinstance(ev, TextOut):
                text.append(ev.text)
            elif isinstance(ev, GroundingViolation):
                result.violations.append(f"{ev.sentence} [{', '.join(ev.figures)}]")
        result.reply = "".join(text)
    result.missing_figures = [f for f in case.expect_figures if f not in result.reply]
    return result


async def run_evals(llm: LLM, packs: Mapping[str, Pack], only: tuple[str, str] | None = None) -> list[CaseResult]:
    """Every case of every pack (or only one, by pack and case ID), each in a fresh session,
    against in-process mock systems."""
    faults = FaultInjector(latency_scale=0)
    clients = {
        name: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://{name}")
        for name, app in assembly.mock_apps(faults, packs).items()
    }
    try:
        store, events = InMemorySessionStore(), SessionEvents()
        actions = ActionFlow(ACTIONS, InMemoryAuditLog())
        backend = assembly.adapters(Gateway(clients, call_timeout_s=2.0))
        runner = assembly.turn_runner(llm, packs, backend, store, events, actions)
        cases = [(pid, case) for pid, pack in packs.items() for case in pack.evals]
        return [await run_case(runner, store, pid, case) for pid, case in cases if only in (None, (pid, case.id))]
    finally:
        for client in clients.values():
            await client.aclose()
