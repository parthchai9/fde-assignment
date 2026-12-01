"""Wires the runtime from its parts: the mock systems, typed adapters, one engine per workflow
pack, and the turn runner. Shared by the app, the tests and the eval runner, so all three run
the same wiring."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI

from servicing.gateway.adapters.cards import CardsAdapter
from servicing.gateway.adapters.crm import CrmAdapter
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.payments import PaymentsAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.core import CallContext, Gateway
from servicing.mocks import cards, crm, loans, payments, policy, serviceops
from servicing.mocks.faults import FaultInjector
from servicing.packs.model import Pack
from servicing.runtime.actions import ActionFlow
from servicing.runtime.engine import Engine
from servicing.runtime.llm import LLM
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import SessionStore
from servicing.runtime.turns import Channel, SessionEvents, TurnRunner
from servicing.settings import Settings
from servicing.tools.base import PackPolicy, ToolDeps

ADAPTERS = {
    "crm": CrmAdapter,
    "loans": LoansAdapter,
    "payments": PaymentsAdapter,
    "policy": PolicyAdapter,
    "serviceops": ServiceOpsAdapter,
    "cards": CardsAdapter,
}


def mock_apps(faults: FaultInjector, packs: Mapping[str, Pack]) -> dict[str, FastAPI]:
    apps = {m.SYSTEM: m.create_app(faults) for m in (crm, loans, payments, serviceops, cards)}
    # The Policy system serves the clauses the packs author in rules.yaml.
    apps[policy.SYSTEM] = policy.create_app(faults, [c for p in packs.values() for c in p.clauses])
    return apps


def adapters(gateway: Gateway) -> dict[str, Any]:
    return {name: cls(gateway) for name, cls in ADAPTERS.items()}


def turn_runner(
    llm: LLM,
    packs: Mapping[str, Pack],
    backend: Mapping[str, Any],
    store: SessionStore,
    events: SessionEvents,
    actions: ActionFlow,
    *,
    max_rounds: int = 4,
    llm_stall_timeout_s: float = 12.0,
    budgets_s: dict[Channel, float] | None = None,
) -> TurnRunner:
    engines = {
        pack_id: Engine(llm, pack, actions=actions, max_rounds=max_rounds, stall_timeout_s=llm_stall_timeout_s)
        for pack_id, pack in packs.items()
    }

    def deps_for(ctx: CallContext, pack_policy: PackPolicy) -> ToolDeps:
        return ToolDeps(ctx=ctx, pack=pack_policy, **backend)

    return TurnRunner(store, engines, deps_for, events, actions, budgets_s)


def make_llm(settings: Settings) -> LLM:
    """Gemini when asked for, or by default when its key is set; otherwise the scripted stand-in."""
    use_gemini = settings.llm == "gemini" or (settings.llm == "auto" and settings.gemini_api_key is not None)
    if not use_gemini:
        return ScriptedLLM(ttft_s=settings.scripted_ttft_s)
    if settings.gemini_api_key is None:
        raise RuntimeError("SERVICING_LLM=gemini needs GEMINI_API_KEY in .env")
    from servicing.runtime.gemini_llm import GeminiLLM  # imported only when used

    return GeminiLLM(
        settings.gemini_api_key.get_secret_value(),
        settings.gemini_model,
        thinking_level=settings.gemini_thinking_level or None,
    )
