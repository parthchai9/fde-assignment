"""Runs a pack's evals.yaml through the real runtime (engine, tools, gateway, mock systems) and
checks tool selection, figures and grounding (ADR-0005, item 7).

With the scripted LLM this proves the harness and the journeys; with a real model it measures
tool-selection accuracy and grounding violations. Results are labelled with the LLM used.
"""

from __future__ import annotations

import asyncio
import time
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
from servicing.runtime.grounding import Grounding, figures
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
    turn_ms: float = 0.0  # the last turn, wall clock
    first_text_ms: float | None = None  # first sentence released in the last turn

    @property
    def tools_ok(self) -> bool:
        """Every expected tool was called. Extra reads are harmless; an extra proposal is not:
        the model tried to start an action the question didn't call for."""
        called, expected = set(self.tools), set(self.case.expect_tools)
        return expected <= called and not {t for t in called - expected if t.startswith("propose_")}

    @property
    def ok(self) -> bool:
        return self.tools_ok and not self.missing_figures and not self.violations


async def run_case(runner: TurnRunner, store: InMemorySessionStore, pack: str, case: EvalCase) -> CaseResult:
    session = await store.create(case.customer, pack)
    result = CaseResult(pack, case)
    for turn in case.turns:
        result = CaseResult(pack, case)  # only the last turn is checked; earlier ones set context
        text = []
        start = time.perf_counter()
        async for ev in runner.run(session.id, turn, "text"):
            if isinstance(ev, ToolStarted):
                result.tools.append(ev.name)
            elif isinstance(ev, TextOut):
                if result.first_text_ms is None:
                    result.first_text_ms = round((time.perf_counter() - start) * 1000, 1)
                text.append(ev.text)
            elif isinstance(ev, GroundingViolation):
                result.violations.append(f"{ev.sentence} [{', '.join(ev.figures)}]")
        result.reply = "".join(text)
        result.turn_ms = round((time.perf_counter() - start) * 1000, 1)
    result.missing_figures = [f for f in case.expect_figures if not _contains_figure(result.reply, f)]
    return result


def _contains_figure(reply: str, expected: str) -> bool:
    """The expected figure appears in the reply, compared as values the way the number check
    compares them (₹24,471 matches 24470.78 and 24,471; dates match in any written form), or the
    expected text appears verbatim (for phrases like "2 days late")."""
    if expected in reply:
        return True
    want_numbers, want_dates = figures(expected)
    if not want_numbers and not want_dates:
        return False
    got = Grounding(set(), set())
    got._add_text(reply)  # noqa: SLF001 - same normalisation as the grounding check
    return not got.unsupported(expected)


async def run_evals(
    llm: LLM, packs: Mapping[str, Pack], only: tuple[str, str] | None = None, pause_s: float = 0.0
) -> list[CaseResult]:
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
        results = []
        for pid, case in cases:
            if only in (None, (pid, case.id)):
                if results and pause_s:
                    await asyncio.sleep(pause_s)  # stay under a provider's requests-per-minute limit
                results.append(await run_case(runner, store, pid, case))
        return results
    finally:
        for client in clients.values():
            await client.aclose()
