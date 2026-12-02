"""Load test (ADR-0009): concurrent conversations against the real app, in separate processes.

Processes, each with its own CPU accounting:
- **App:** one to N app processes, started the way `make run` starts the app (uvicorn, one
  process each), with the scripted LLM. These are what is measured.
- **Mock systems:** one uvicorn server with several workers (`bench/mock_server.py`), reached over
  loopback HTTP, as real backends would be over the network.
- **Load generators:** several processes acting as customers. Each customer makes back-to-back
  visits: sign in, open the chat WebSocket, then a few read-only journeys from the workflow
  packs' evals in one session (switching product when a journey needs it), pausing between
  turns. With several app processes, customers are spread across them evenly, as a load
  balancer would.

Per concurrency step it reports turns/s; partial answers (a backend call failed or was refused,
the usual first sign of overload); client-side turn time, first sentence and connect time (sign
in to chat open); the wait outside the turn (client time minus the app's own turn time: queueing
in a busy process, plus the WebSocket); model, tool, backend-call and runtime-added time, from a
sample of the app's traces fetched after the step; and CPU per process, so a step where the mocks
or generators were the bottleneck shows.

What is real and what is simulated:
- Real: the app process end to end (HTTP, sessions, WebSocket, engine, tools, gateway, number
  check, tracing, INFO logs), and HTTP to the backends.
- Simulated: the LLM (scripted; first-token delay plus a gap per word, so turns stay open as long
  as streaming would keep them); backend latency (synthetic). No STT or TTS: voice CPU is
  measured separately (bench/voice_cpu.py).

Usage: uv run python bench/load.py [--apps 1] [--levels 1,10,...] [--step-s 30] [--think-s 3]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import resource
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import httpx
import websockets
from harness import ROOT, metadata, percentiles, save, turn_metrics

from servicing.packs.loader import load_default_packs
from servicing.settings import Settings

TURN_TIMEOUT_S = 60.0
TRACE_SAMPLE_PER_APP = 1_000  # recent turns per app whose traces are fetched for the runtime-added time
SATURATED_CPU_PCT = 80.0  # a mock worker or generator above this may have limited the step

# --- load generator (runs in its own process) ---


def generate(job: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(_generate(**job))


async def _generate(
    apps: list[str],
    journeys: list,
    journeys_per_visit: int,
    users: int,
    first_user: int,
    start_at: float,
    step_s: float,
    think_s: float,
) -> dict[str, Any]:
    cpu0 = time.process_time()
    out: dict[str, list] = {"turns": [], "connects": [], "failures": []}
    rng = random.Random(first_user)
    await asyncio.sleep(max(start_at - time.time(), 0))
    deadline = start_at + step_s
    await asyncio.gather(
        *(
            _customer(apps[(first_user + i) % len(apps)], journeys, journeys_per_visit, think_s, deadline, rng, out)
            for i in range(users)
        )
    )
    return {**out, "cpu_s": time.process_time() - cpu0, "end": time.time()}


async def _customer(
    base: str, journeys: list, per_visit: int, think_s: float, deadline: float, rng, out: dict[str, list]
) -> None:
    """Back-to-back visits. A visit signs in once, opens the chat once, and runs a few of that
    customer's journeys in one session, switching product when a journey needs it."""
    app_port = int(base.rsplit(":", 1)[1])  # identifies the app process in the results
    await asyncio.sleep(rng.uniform(0, think_s))  # stagger the start, as real arrivals would be
    async with httpx.AsyncClient(base_url=base, timeout=TURN_TIMEOUT_S) as http:
        while time.time() < deadline:
            first = rng.choice(journeys)  # weights customers by how many journeys they have
            own = [j for j in journeys if j[1] == first[1]]
            visit = [first, *(rng.choice(own) for _ in range(per_visit - 1))]
            try:
                connect_start = time.perf_counter()
                login = await http.post("/api/login", json={"customer_id": first[1]})
                login.raise_for_status()
                current = login.json()["pack"]["id"]
                cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
                ws_url = base.replace("http://", "ws://") + "/ws/chat"
                async with websockets.connect(ws_url, additional_headers={"Cookie": cookie}, max_size=None) as ws:
                    out["connects"].append((time.perf_counter() - connect_start) * 1000)  # sign-in to chat open
                    for pack, _, texts in visit:
                        if pack != current:
                            (await http.post("/api/pack", json={"pack_id": pack})).raise_for_status()
                            current = pack
                        for text in texts:
                            if time.time() >= deadline:
                                return
                            record = await _turn(ws, text)
                            record["app"] = app_port
                            out["turns"].append(record)
                            await asyncio.sleep(rng.uniform(0.5, 1.5) * think_s)
            except Exception as exc:  # noqa: BLE001 - every failure is counted and reported, never hidden
                out["failures"].append(f"{type(exc).__name__}: {str(exc)[:160]}")
                await asyncio.sleep(think_s)


async def _turn(ws, text: str) -> dict[str, Any]:
    start = time.perf_counter()
    await ws.send(json.dumps({"text": text}))
    first_text_ms = None
    partial = False
    async with asyncio.timeout(TURN_TIMEOUT_S):
        while True:
            ev = json.loads(await ws.recv())
            kind = ev["type"]
            if kind == "text" and first_text_ms is None and ev["text"].strip():
                first_text_ms = (time.perf_counter() - start) * 1000
            elif kind == "tool_finished" and ev["status"] != "ok":
                partial = True
            elif kind == "error":
                raise RuntimeError(ev["message"])
            elif kind == "turn_end":
                client_ms = (time.perf_counter() - start) * 1000
                return {
                    "client_ms": client_ms,
                    "first_text_ms": first_text_ms,
                    "server_ms": ev["ms"],
                    "wait_ms": max(client_ms - ev["ms"], 0.0),
                    "trace_id": ev["trace_id"],
                    "partial": partial,
                    "done_at": time.time(),
                }


# --- processes under test ---


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cpu_seconds(pids: list[int]) -> dict[int, float]:
    """Cumulative CPU time per process, from ps (user + system)."""
    out = subprocess.run(
        ["ps", "-o", "pid=,time=", "-p", ",".join(map(str, pids))], capture_output=True, text=True
    ).stdout
    found = {}
    for line in out.splitlines():
        pid, cpu = line.split()
        days, _, clock = cpu.rpartition("-")  # [dd-][hh:]mm:ss[.ss]
        parts = [float(p) for p in clock.split(":")]
        found[int(pid)] = float(days or 0) * 86400 + sum(v * 60**i for i, v in enumerate(reversed(parts)))
    return found


def _children(pid: int) -> list[int]:
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [int(p) for p in out.split()]


async def _wait_ready(url: str, timeout_s: float = 60.0) -> None:
    async with httpx.AsyncClient(timeout=2.0) as client:
        for _ in range(int(timeout_s * 10)):
            with contextlib.suppress(httpx.HTTPError):
                if (await client.get(url)).status_code == 200:
                    return
            await asyncio.sleep(0.1)
    raise RuntimeError(f"not ready after {timeout_s} s: {url}")


def _raise_open_file_limit(target: int = 16_384) -> None:
    """Thousands of sockets need more than macOS's default of 256 open files per process. Child
    processes (the app, mocks and generators) inherit the raised limit."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < target:
        new_soft = target if hard == resource.RLIM_INFINITY else min(target, hard)
        resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))


def _warm(_: int) -> None:
    time.sleep(0.5)  # holds a pool worker briefly, so every worker is started and imported before step one


@contextlib.contextmanager
def _processes(n_apps: int, mock_workers: int, ttft_s: float, loop: str, log_dir: Path):
    """Start the mock server and the app processes; stop them all on exit."""
    procs: list[subprocess.Popen] = []
    uvicorn = [sys.executable, "-m", "uvicorn", "--factory", "--host", "127.0.0.1", "--no-access-log", "--loop", loop]
    try:
        mock_port = _free_port()
        mock_log = (log_dir / "mocks.log").open("w")
        mocks = subprocess.Popen(
            [*uvicorn, "mock_server:app", "--app-dir", "bench", "--port", str(mock_port)]
            + ["--workers", str(mock_workers), "--log-level", "warning"],
            cwd=ROOT,
            stdout=mock_log,
            stderr=subprocess.STDOUT,
        )
        procs.append(mocks)
        env = {k: v for k, v in os.environ.items() if k not in ("SERVICING_TRACE_FILE", "OTEL_EXPORTER_OTLP_ENDPOINT")}
        env |= {
            "SERVICING_LLM": "scripted",  # never a real model, whatever .env says
            "SERVICING_SCRIPTED_TTFT_S": str(ttft_s),
            "SERVICING_BACKEND_MODE": "http",
            "SERVICING_BACKEND_BASE_URL": f"http://127.0.0.1:{mock_port}",
        }
        apps = []
        for i in range(n_apps):
            port = _free_port()
            log = (log_dir / f"app-{i}.log").open("w")
            proc = subprocess.Popen(
                [*uvicorn, "servicing.web.app:create_app", "--port", str(port), "--log-level", "warning"],
                cwd=ROOT,
                env=env | {"SERVICING_PORT": str(port)},
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            procs.append(proc)
            apps.append((f"http://127.0.0.1:{port}", proc.pid))
        yield f"http://127.0.0.1:{mock_port}", mocks.pid, apps
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


# --- traces: what the runtime itself added ---


async def _runtime_added(app_url: str, turns: list[dict]) -> list[dict]:
    """Fetch the traces of the app's most recent turns from its dev-panel endpoint (after the
    step, so the fetching isn't measured) and compute each turn's metrics from them."""
    recent = sorted(turns, key=lambda t: t["done_at"])[-TRACE_SAMPLE_PER_APP:]
    async with httpx.AsyncClient(base_url=app_url, timeout=30.0) as http:
        (await http.post("/api/login", json={"customer_id": "C001"})).raise_for_status()
        gate = asyncio.Semaphore(16)

        async def one(trace_id: str) -> dict | None:
            async with gate:
                r = await http.get(f"/api/dev/trace/{trace_id}")
            if r.status_code != 200:
                return None  # evicted from the app's buffer of recent traces
            spans = [
                {**s, "start_ns": s["start_ms"] * 1e6, "end_ns": (s["start_ms"] + s["ms"]) * 1e6}
                for s in r.json()["spans"]
            ]
            return turn_metrics(spans)

        found = await asyncio.gather(*(one(t["trace_id"]) for t in recent))
    return [m for m in found if m is not None]


# --- one step ---


async def step(pool, apps: list[tuple[str, int]], mock_pids: list[int], journeys, users: int, args) -> dict[str, Any]:
    urls = [url for url, _ in apps]
    per_gen = [users // args.generators + (1 if g < users % args.generators else 0) for g in range(args.generators)]
    firsts = [sum(per_gen[:g]) for g in range(args.generators)]
    start_at = time.time() + 2.0
    jobs = [
        {
            "apps": urls,
            "journeys": journeys,
            "journeys_per_visit": args.journeys_per_visit,
            "users": n,
            "first_user": first,
            "start_at": start_at,
            "step_s": args.step_s,
            "think_s": args.think_s,
        }
        for n, first in zip(per_gen, firsts, strict=True)
        if n
    ]
    app_pids = [pid for _, pid in apps]
    loop = asyncio.get_running_loop()
    futures = [loop.run_in_executor(pool, generate, job) for job in jobs]
    await asyncio.sleep(max(start_at - time.time(), 0))
    cpu0 = _cpu_seconds(app_pids + mock_pids)
    results = await asyncio.gather(*futures)
    cpu1 = _cpu_seconds(app_pids + mock_pids)
    wall = max(r["end"] for r in results) - start_at

    def cpu_pct(pid: int) -> float:
        return round((cpu1.get(pid, 0) - cpu0.get(pid, 0)) / wall * 100, 1)

    turns = [t for r in results for t in r["turns"]]
    connects = [c for r in results for c in r["connects"]]
    failures = [f for r in results for f in r["failures"]]
    sampled: list[dict] = []
    for url, _ in apps:
        port = int(url.rsplit(":", 1)[1])
        sampled += await _runtime_added(url, [t for t in turns if t["app"] == port])
    mock_cpu = [cpu_pct(p) for p in mock_pids]
    gen_cpu = [round(r["cpu_s"] / wall * 100, 1) for r in results]
    return {
        "users": users,
        "apps": len(apps),
        "wall_s": round(wall, 1),
        "turns": len(turns),
        "turns_per_s": round(len(turns) / wall, 1),
        "app_cpu_pct_of_one_core": [cpu_pct(p) for p in app_pids],
        # All app processes' CPU per turn: what sizing needs (turns per second per core = 1000 / this).
        "app_cpu_ms_per_turn": round(sum(cpu1.get(p, 0) - cpu0.get(p, 0) for p in app_pids) / len(turns) * 1000, 1)
        if turns
        else None,
        "turn_ms": percentiles(t["client_ms"] for t in turns),
        "first_text_ms": percentiles(t["first_text_ms"] for t in turns),
        "server_turn_ms": percentiles(t["server_ms"] for t in turns),
        "wait_ms": percentiles(t["wait_ms"] for t in turns),
        "connect_ms": percentiles(connects),
        "engine_added_ms": percentiles(m["engine_added_ms"] for m in sampled),
        "llm_ms": percentiles(m["llm_ms"] for m in sampled),
        "tool_wall_ms": percentiles(m["tool_wall_ms"] for m in sampled),
        "backend_call_ms": percentiles(b["ms"] for m in sampled for b in m["backend"] if b["outcome"] == "ok"),
        "traces_sampled": len(sampled),
        "partial_answers": sum(1 for t in turns if t["partial"]),
        "failures": len(failures),
        "failure_examples": sorted(set(failures))[:3],
        "mock_cpu_pct_max_worker": max(mock_cpu, default=0.0),
        "mock_cpu_pct_total": round(sum(mock_cpu), 1),
        "generator_cpu_pct_max": max(gen_cpu, default=0.0),
        "limited_by_harness": max(mock_cpu, default=0.0) > SATURATED_CPU_PCT
        or max(gen_cpu, default=0.0) > SATURATED_CPU_PCT,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apps", type=int, default=1, help="app processes (customers spread evenly)")
    parser.add_argument("--levels", default="1,10,50,100,250,300,350,400,500,750,1000")
    parser.add_argument("--step-s", type=float, default=30.0, help="seconds per concurrency level")
    parser.add_argument("--think-s", type=float, default=3.0, help="mean customer pause between turns")
    parser.add_argument("--ttft-s", type=float, default=0.35, help="simulated LLM first-token delay")
    parser.add_argument("--journeys-per-visit", type=int, default=3, help="journeys per sign-in and chat")
    parser.add_argument("--generators", type=int, default=4, help="load-generator processes")
    parser.add_argument("--mock-workers", type=int, default=3, help="worker processes of the mock server")
    # uvicorn's default loop is uvloop. On macOS under this load, uvloop servers accepted new
    # connections so slowly that connecting took 10+ s and backend calls timed out while the
    # processes were idle; the asyncio loop did not. Re-measure uvloop on Linux before production.
    parser.add_argument("--loop", choices=["asyncio", "uvloop"], default="asyncio", help="event loop of every server")
    args = parser.parse_args()
    levels = [int(x) for x in args.levels.split(",")]

    packs = load_default_packs(Settings(_env_file=None).packs_dir)
    # Read-only journeys only: repeated actions would be refused as duplicates, which isn't load.
    journeys = [
        (p.id, c.customer, c.turns)
        for p in packs.values()
        for c in p.evals
        if not any(t.startswith("propose_") for t in c.expect_tools)
    ]
    _raise_open_file_limit()
    log_dir = Path(tempfile.mkdtemp(prefix="servicing-load-"))
    print(f"process logs in {log_dir}")

    results = []
    with (
        _processes(args.apps, args.mock_workers, args.ttft_s, args.loop, log_dir) as (mock_url, mock_pid, apps),
        ProcessPoolExecutor(args.generators, mp_context=get_context("spawn")) as pool,
    ):
        await _wait_ready(f"{mock_url}/policy/clauses/FR-2")
        for url, _ in apps:
            await _wait_ready(f"{url}/api/config")
        mock_pids = [mock_pid, *_children(mock_pid)]
        list(pool.map(_warm, range(args.generators)))
        for users in levels:
            r = await step(pool, apps, mock_pids, journeys, users, args)
            results.append(r)
            print(
                f"  {users:>5} users: {r['turns_per_s']:>6} turns/s  turn p50/p95 {r['turn_ms']['p50']}/"
                f"{r['turn_ms']['p95']} ms  connect p50/p95 {r['connect_ms']['p50']}/{r['connect_ms']['p95']} ms  "
                f"model p50 {r['llm_ms']['p50']} tools p50 {r['tool_wall_ms']['p50']} backend call p95 "
                f"{r['backend_call_ms']['p95']} ms  wait p95 {r['wait_ms']['p95']} ms  runtime-added p95 "
                f"{r['engine_added_ms']['p95']} ms  app cpu {r['app_cpu_pct_of_one_core']}%  "
                f"mocks max {r['mock_cpu_pct_max_worker']}%  gen max {r['generator_cpu_pct_max']}%  "
                f"failures {r['failures']}"
            )

    result = {
        **metadata(
            "load",
            labels={
                "llm": f"scripted-mock, simulated timing (first token {args.ttft_s} s, then a word every 20 ms)",
                "backends": f"mock systems in a separate server process ({args.mock_workers} workers) over "
                "loopback HTTP, synthetic latency",
                "providers": "none (no STT, TTS or LLM provider involved)",
                "app": f"{args.apps} app process(es), started as `make run` starts the app (uvicorn, one event "
                f"loop each), INFO logs to a file; event loop {args.loop} in every server",
                "load_generators": f"{args.generators} separate processes; each customer makes back-to-back visits: "
                f"sign in, open the chat WebSocket, then {args.journeys_per_visit} read-only journeys from the packs' "
                "evals in one session",
            },
            apps=args.apps,
            journeys_per_visit=args.journeys_per_visit,
            nice=os.nice(0),
            mock_processes_measured=len(mock_pids),
            step_s=args.step_s,
            think_s=args.think_s,
        ),
        "steps": results,
    }
    print(f"wrote {save(result, 'load')}")


if __name__ == "__main__":
    asyncio.run(main())
