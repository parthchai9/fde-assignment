"""Shared setup for the bench and load scripts: the real runtime (engine, tools, gateway, action
flow) against the mock systems, with tracing on, plus run metadata and percentile helpers.

Two backend transports:
- "http": the mocks behind a real uvicorn server on loopback, so each backend call is a real
  HTTP request (the bench).
- "asgi": in-process ASGI transport, no sockets (the load test, so the client's connection
  pool isn't what saturates). Either way the mocks share this process (ADR-0006, ADR-0009).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import platform
import socket
import subprocess
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.routing import Mount

from servicing import assembly, telemetry
from servicing.gateway.breaker import CircuitBreaker
from servicing.gateway.core import Gateway
from servicing.mocks.faults import FaultInjector
from servicing.packs.loader import load_default_packs
from servicing.runtime.actions import ActionFlow
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.llm import LLM
from servicing.runtime.session import InMemorySessionStore
from servicing.runtime.turns import SessionEvents, TurnRunner
from servicing.settings import Settings
from servicing.tools.actions import ACTIONS

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "bench" / "results"


@dataclass
class Runtime:
    runner: TurnRunner
    store: InMemorySessionStore
    faults: FaultInjector
    gateway: Gateway
    packs: dict


@contextlib.asynccontextmanager
async def runtime(
    llm: LLM, *, transport: Literal["http", "asgi"], settings: Settings | None = None
) -> AsyncIterator[Runtime]:
    settings = settings or Settings(_env_file=None)
    packs = load_default_packs(settings.packs_dir)
    faults = FaultInjector(latency_scale=settings.mock_latency_scale, seed=settings.fault_seed)
    apps = assembly.mock_apps(faults, packs)
    async with contextlib.AsyncExitStack() as stack:
        if transport == "http":
            base = await stack.enter_async_context(
                _serve(Starlette(routes=[Mount(f"/{n}", a) for n, a in apps.items()]))
            )
            clients = {n: httpx.AsyncClient(base_url=f"{base}/{n}") for n in apps}
        else:
            clients = {
                n: httpx.AsyncClient(transport=httpx.ASGITransport(app=a), base_url=f"http://{n}")
                for n, a in apps.items()
            }
        for client in clients.values():
            stack.push_async_callback(client.aclose)
        gateway = Gateway(
            clients,
            call_timeout_s=settings.call_timeout_s,
            breaker_factory=lambda: CircuitBreaker(settings.breaker_failure_threshold, settings.breaker_cooldown_s),
        )
        store = InMemorySessionStore()
        actions = ActionFlow(ACTIONS, InMemoryAuditLog(), new_otp=lambda: "123456")
        runner = assembly.turn_runner(
            llm,
            packs,
            assembly.adapters(gateway),
            store,
            SessionEvents(),
            actions,
            max_rounds=settings.max_tool_rounds,
            budgets_s={"text": settings.turn_budget_text_s, "voice": settings.turn_budget_voice_s, "ui": 10.0},
        )
        yield Runtime(runner, store, faults, gateway, packs)


@contextlib.asynccontextmanager
async def _serve(app) -> AsyncIterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn exposes no startup event
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def run_turn(rt: Runtime, session_id: str, text: str) -> str:
    """Run one text turn to the end; returns its trace ID."""
    trace_id = ""
    queue = rt.runner._events.subscribe(session_id)  # noqa: SLF001 - the turn_start event carries the trace ID
    try:
        async for _ in rt.runner.run(session_id, text, "text"):
            pass
        while not queue.empty():
            ev = queue.get_nowait()
            if ev["type"] == "turn_end":
                trace_id = ev["trace_id"]
    finally:
        rt.runner._events.unsubscribe(session_id, queue)  # noqa: SLF001
    return trace_id


def turn_metrics(spans: list[dict[str, Any]]) -> dict[str, Any]:
    """One turn's measurements, from its trace."""
    turn = next(s for s in spans if s["name"] == "turn")
    llm = [s for s in spans if s["name"] == "llm"]
    tools = [s for s in spans if s["name"] == "tool"]
    backend = [s for s in spans if s["name"] == "backend"]
    actions = [s for s in spans if s["name"] == "action"]
    # Waiting on tools, and on an action's submission to Service Operations (not a tool call).
    tool_wall = _union_ms((s["start_ns"], s["end_ns"]) for s in tools + actions)
    llm_ms = sum(s["ms"] for s in llm)
    return {
        "turn_ms": turn["ms"],
        "first_text_ms": turn["attrs"].get("turn.first_text_ms"),
        "llm_ms": llm_ms,
        "llm_rounds": len(llm),
        "tool_wall_ms": tool_wall,
        # What the runtime itself adds: session load and save, the tool loop, the number check,
        # events. The turn minus model time minus time spent waiting on tools.
        "engine_added_ms": max(turn["ms"] - llm_ms - tool_wall, 0.0),
        "grounding_check_ms": sum(s["attrs"].get("grounding.check_ms", 0) for s in llm),
        "grounding_dropped": sum(s["attrs"].get("grounding.dropped", 0) for s in llm),
        "backend": [
            {
                "system": s["attrs"].get("backend.system"),
                "op": s["attrs"].get("backend.op"),
                "attempt": s["attrs"].get("backend.attempt"),
                "outcome": s["attrs"].get("backend.outcome"),
                "ms": s["ms"],
            }
            for s in backend
        ],
        "tools": [
            {"name": s["attrs"].get("tool.name"), "status": s["attrs"].get("tool.status"), "ms": s["ms"]} for s in tools
        ],
        "partial": any(s["attrs"].get("tool.partial") or s["attrs"].get("tool.status") != "ok" for s in tools),
    }


def _union_ms(intervals: Iterable[tuple[int, int]]) -> float:
    total, end = 0, None
    for start, stop in sorted(intervals):
        if end is None or start > end:
            total += stop - start
            end = stop
        elif stop > end:
            total += stop - end
            end = stop
    return round(total / 1e6, 3)


def percentiles(values: Iterable[float | None]) -> dict[str, float | int | None]:
    """p50/p95/p99 by the nearest-rank method, plus n and max."""
    xs = sorted(v for v in values if v is not None)
    if not xs:
        return {"n": 0, "p50": None, "p95": None, "p99": None, "max": None}

    def rank(p: float) -> float:
        return round(xs[max(math.ceil(p / 100 * len(xs)) - 1, 0)], 1)

    return {"n": len(xs), "p50": rank(50), "p95": rank(95), "p99": rank(99), "max": round(xs[-1], 1)}


def metadata(kind: str, **labels: Any) -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()

    return {
        "kind": kind,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "--short", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "machine": {
            "platform": platform.platform(),
            "processor": _cpu(),
            "cpus": __import__("os").cpu_count(),
            "python": platform.python_version(),
        },
        **labels,
    }


def _cpu() -> str:
    try:
        out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout
        return out.strip() or platform.processor()
    except FileNotFoundError:
        return platform.processor()


def save(result: dict[str, Any], name: str) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"{name}-{stamp}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    return path


def spans_for(buffer: telemetry.SpanBuffer, trace_id: str) -> list[dict[str, Any]]:
    return buffer.trace(trace_id)
