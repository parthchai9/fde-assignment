from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from servicing import assembly
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.core import CallContext, Gateway
from servicing.mocks.faults import FaultInjector
from servicing.packs.loader import load_default_packs
from servicing.runtime.actions import ActionFlow
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.settings import Settings
from servicing.tools.actions import ACTIONS
from servicing.tools.base import PackPolicy, ToolDeps

PACKS = load_default_packs(Path(__file__).parents[1] / "packs")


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

    def deps(self, customer_id: str = "C001", budget_s: float = 10.0, pack: str = "loans") -> ToolDeps:
        ctx = CallContext.with_budget(customer_id, budget_s)
        return ToolDeps(ctx=ctx, pack=PACKS[pack].policy, **self.adapters)

    def deps_for(self) -> Callable[[CallContext, PackPolicy], ToolDeps]:
        return lambda ctx, policy: ToolDeps(ctx=ctx, pack=policy, **self.adapters)


async def make_backends(latency_scale: float = 0, call_timeout_s: float = 2.0, **gateway_kwargs):
    faults = FaultInjector(latency_scale=latency_scale)
    apps = assembly.mock_apps(faults, PACKS)
    clients = {
        name: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://{name}")
        for name, app in apps.items()
    }
    gateway = Gateway(clients, call_timeout_s=call_timeout_s, **gateway_kwargs)
    adapters = assembly.adapters(gateway)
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


def make_engine(flow: ActionFlow | None = None, pack: str = "loans") -> Engine:
    return Engine(ScriptedLLM(ttft_s=0), PACKS[pack], actions=flow or make_flow())


def make_runner(
    backends: Backends | None,
    store: InMemorySessionStore,
    events: SessionEvents,
    flow: ActionFlow | None = None,
) -> TurnRunner:
    flow = flow or make_flow()
    engines = {pack_id: make_engine(flow, pack_id) for pack_id in PACKS}
    return TurnRunner(store, engines, backends.deps_for() if backends else None, events, flow)


@pytest.fixture
def engine() -> Engine:
    return make_engine()


class Harness:
    def __init__(self, backends, **flow_kwargs):
        self.backends = backends
        self.audit = InMemoryAuditLog()
        self.store, self.events = InMemorySessionStore(), SessionEvents()
        self.runner = make_runner(backends, self.store, self.events, make_flow(audit=self.audit, **flow_kwargs))

    async def start(self, customer_id: str = "C001", pack: str = "loans") -> str:
        session = await self.store.create(customer_id, pack)
        self.sid, self.queue = session.id, self.events.subscribe(session.id)
        return session.id

    def _drain(self) -> list[dict]:
        out = []
        while not self.queue.empty():
            out.append(self.queue.get_nowait())
        return out

    async def say(self, text: str, channel: str = "text") -> tuple[str, list[dict]]:
        async for _ in self.runner.run(self.sid, text, channel):
            pass
        events = self._drain()
        return "".join(e["text"] for e in events if e["type"] == "text"), events

    async def press(self, proposal_id: str, decision: str, otp: str | None = None) -> tuple[str, list[dict]]:
        async for _ in self.runner.decide(self.sid, proposal_id, decision, otp):
            pass
        events = self._drain()
        return "".join(e["text"] for e in events if e["type"] == "text"), events

    async def requests(self, customer_id: str = "C001"):
        return await self.backends.serviceops.requests(self.backends.deps(customer_id).ctx)

    async def session(self):
        return await self.store.get(self.sid)


def proposal_of(events: list[dict]) -> dict:
    return next(e["proposal"] for e in events if e["type"] == "tool_finished" and e.get("proposal"))
