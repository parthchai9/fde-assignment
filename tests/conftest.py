from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import httpx
import pytest

from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.core import CallContext, Gateway
from servicing.mocks import loans as loans_mock
from servicing.mocks import policy as policy_mock
from servicing.mocks.faults import FaultInjector
from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.settings import Settings
from servicing.tools.base import ToolDeps, ToolRegistry
from servicing.tools.loans import LOAN_TOOLS


@pytest.fixture
def settings() -> Settings:
    # Instant, in-process and independent of any local .env.
    return Settings(_env_file=None, backend_mode="inprocess", mock_latency_scale=0, scripted_ttft_s=0)


@dataclass
class Backends:
    """The mock systems behind a real gateway, in-process (ASGI transport, no sockets)."""

    faults: FaultInjector
    gateway: Gateway
    loans: LoansAdapter
    policy: PolicyAdapter

    def deps(self, customer_id: str = "C001", budget_s: float = 10.0) -> ToolDeps:
        ctx = CallContext.with_budget(customer_id, budget_s)
        return ToolDeps(ctx=ctx, loans=self.loans, policy=self.policy)

    def deps_for(self) -> Callable[[CallContext], ToolDeps]:
        return lambda ctx: ToolDeps(ctx=ctx, loans=self.loans, policy=self.policy)


async def make_backends(latency_scale: float = 0, call_timeout_s: float = 2.0, **gateway_kwargs):
    faults = FaultInjector(latency_scale=latency_scale)
    apps = {"loans": loans_mock.create_app(faults), "policy": policy_mock.create_app(faults)}
    clients = {
        name: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://{name}")
        for name, app in apps.items()
    }
    gateway = Gateway(clients, call_timeout_s=call_timeout_s, **gateway_kwargs)
    return Backends(faults, gateway, LoansAdapter(gateway), PolicyAdapter(gateway)), clients


@pytest.fixture
async def backends() -> AsyncIterator[Backends]:
    b, clients = await make_backends()
    yield b
    for client in clients.values():
        await client.aclose()


@pytest.fixture
def engine() -> Engine:
    return Engine(ScriptedLLM(ttft_s=0), ToolRegistry(LOAN_TOOLS))
