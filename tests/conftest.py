from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from servicing.gateway.adapters.crm import CrmAdapter
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.payments import PaymentsAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.core import CallContext, Gateway
from servicing.mocks import crm, loans, payments, policy, serviceops
from servicing.mocks.faults import FaultInjector
from servicing.runtime.actions import ActionFlow
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.settings import Settings
from servicing.tools.actions import ACTIONS
from servicing.tools.base import ToolDeps, ToolRegistry
from servicing.tools.loans import LOAN_TOOLS
from servicing.tools.payments import PAYMENT_TOOLS

ALL_TOOLS = LOAN_TOOLS + PAYMENT_TOOLS
MOCKS = {"crm": crm, "loans": loans, "payments": payments, "policy": policy, "serviceops": serviceops}
ADAPTERS = {
    "crm": CrmAdapter,
    "loans": LoansAdapter,
    "payments": PaymentsAdapter,
    "policy": PolicyAdapter,
    "serviceops": ServiceOpsAdapter,
}


@pytest.fixture
def settings() -> Settings:
    # Instant, in-process and independent of any local .env.
    return Settings(_env_file=None, backend_mode="inprocess", mock_latency_scale=0, scripted_ttft_s=0)


@dataclass
class Backends:
    """The mock systems behind a real gateway, in-process (ASGI transport, no sockets)."""

    faults: FaultInjector
    gateway: Gateway
    adapters: dict[str, Any] = field(default_factory=dict)

    @property
    def loans(self) -> LoansAdapter:
        return self.adapters["loans"]

    @property
    def policy(self) -> PolicyAdapter:
        return self.adapters["policy"]

    @property
    def serviceops(self) -> ServiceOpsAdapter:
        return self.adapters["serviceops"]

    def deps(self, customer_id: str = "C001", budget_s: float = 10.0) -> ToolDeps:
        return ToolDeps(ctx=CallContext.with_budget(customer_id, budget_s), **self.adapters)

    def deps_for(self) -> Callable[[CallContext], ToolDeps]:
        return lambda ctx: ToolDeps(ctx=ctx, **self.adapters)


async def make_backends(latency_scale: float = 0, call_timeout_s: float = 2.0, **gateway_kwargs):
    faults = FaultInjector(latency_scale=latency_scale)
    clients = {
        name: httpx.AsyncClient(transport=httpx.ASGITransport(app=module.create_app(faults)), base_url=f"http://{name}")
        for name, module in MOCKS.items()
    }
    gateway = Gateway(clients, call_timeout_s=call_timeout_s, **gateway_kwargs)
    adapters = {name: cls(gateway) for name, cls in ADAPTERS.items()}
    return Backends(faults, gateway, adapters), clients


@pytest.fixture
async def backends() -> AsyncIterator[Backends]:
    b, clients = await make_backends()
    yield b
    for client in clients.values():
        await client.aclose()


def make_flow(**kwargs) -> ActionFlow:
    kwargs.setdefault("new_otp", lambda: "123456")  # deterministic stub code
    return ActionFlow(ACTIONS, kwargs.pop("audit", None) or InMemoryAuditLog(), **kwargs)


def make_engine(flow: ActionFlow | None = None) -> Engine:
    return Engine(ScriptedLLM(ttft_s=0), ToolRegistry(ALL_TOOLS), actions=flow or make_flow())


def make_runner(
    backends: Backends | None,
    store: InMemorySessionStore,
    events: SessionEvents,
    flow: ActionFlow | None = None,
) -> TurnRunner:
    flow = flow or make_flow()
    return TurnRunner(store, make_engine(flow), backends.deps_for() if backends else None, events, flow)


@pytest.fixture
def engine() -> Engine:
    return make_engine()
