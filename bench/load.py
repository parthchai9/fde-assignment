"""Load test (ADR-0009): concurrent conversations against one process, ramping toward 1,000.

Each simulated customer repeatedly holds a conversation (an eval journey from either pack, in a
fresh session) with think time between turns, for the duration of each step. Reports turn time,
the time the runtime itself adds, throughput, event-loop lag and CPU per step, and the step
where the process saturates.

What is real and what is mocked:
- Real: the whole runtime path, with tracing on, in one Python process and one event loop.
- Simulated: the LLM (scripted; its timing is simulated as a first-token delay plus a per-word
  gap, so turns stay open as long as streaming would keep them); the backend systems (in-process
  ASGI, synthetic latency). Mocks share the process and its CPU, which makes this pessimistic
  for the runtime alone. No STT or TTS: voice cost is measured separately.

Usage: uv run python bench/load.py [--levels 1,10,50,100,250,500,1000,1500,2000] [--step-s 30] [--think-s 3]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import random
import time

from harness import metadata, percentiles, run_turn, runtime, save, turn_metrics

from servicing import telemetry
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.settings import Settings


async def loop_lag(stop: asyncio.Event, samples: list[float], interval_s: float = 0.05) -> None:
    """How late the event loop runs a timer: the clearest sign one process is saturated."""
    while not stop.is_set():
        start = time.perf_counter()
        await asyncio.sleep(interval_s)
        samples.append(max((time.perf_counter() - start - interval_s) * 1000, 0.0))


async def customer(rt, journeys, think_s: float, deadline: float, rng: random.Random, spans, out: list) -> None:
    await asyncio.sleep(rng.uniform(0, think_s))  # stagger the start, as real arrivals would be
    while time.perf_counter() < deadline:
        pack, customer_id, turns = rng.choice(journeys)
        session = await rt.store.create(customer_id, pack)
        for text in turns:
            if time.perf_counter() >= deadline:
                return
            trace_id = await run_turn(rt, session.id, text)
            found = spans.trace(trace_id)
            if found:
                out.append(turn_metrics(found))
            await asyncio.sleep(rng.uniform(0.5, 1.5) * think_s)


async def step(rt, journeys, users: int, step_s: float, think_s: float, spans) -> dict:
    turns: list[dict] = []
    lag: list[float] = []
    stop = asyncio.Event()
    lag_task = asyncio.create_task(loop_lag(stop, lag))
    cpu0, wall0 = time.process_time(), time.perf_counter()
    deadline = wall0 + step_s
    rng = random.Random(users)
    await asyncio.gather(*(customer(rt, journeys, think_s, deadline, rng, spans, turns) for _ in range(users)))
    wall = time.perf_counter() - wall0
    cpu = time.process_time() - cpu0
    stop.set()
    await lag_task
    return {
        "users": users,
        "wall_s": round(wall, 1),
        "turns": len(turns),
        "turns_per_s": round(len(turns) / wall, 1),
        "cpu_pct_of_one_core": round(cpu / wall * 100, 1),
        "turn_ms": percentiles(t["turn_ms"] for t in turns),
        "first_text_ms": percentiles(t["first_text_ms"] for t in turns),
        "engine_added_ms": percentiles(t["engine_added_ms"] for t in turns),
        "loop_lag_ms": percentiles(lag),
        "errors": sum(1 for t in turns if t["partial"]),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", default="1,10,50,100,250,500,1000,1500,2000")
    parser.add_argument("--step-s", type=float, default=30.0, help="seconds per concurrency level")
    parser.add_argument("--think-s", type=float, default=3.0, help="mean customer pause between turns")
    parser.add_argument("--ttft-s", type=float, default=0.35, help="simulated LLM first-token delay")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    spans = telemetry.setup()
    settings = Settings(_env_file=None)
    levels = [int(x) for x in args.levels.split(",")]

    results = []
    async with runtime(ScriptedLLM(ttft_s=args.ttft_s), transport="asgi", settings=settings) as rt:
        # Read-only journeys only: repeated actions would be refused as duplicates, which isn't load.
        journeys = [
            (p.id, c.customer, c.turns)
            for p in rt.packs.values()
            for c in p.evals
            if not any(t.startswith("propose_") for t in c.expect_tools)
        ]
        for users in levels:
            spans.clear()
            r = await step(rt, journeys, users, args.step_s, args.think_s, spans)
            results.append(r)
            print(
                f"  {users:>5} users: {r['turns_per_s']:>6} turns/s  turn p50/p95 {r['turn_ms']['p50']}/"
                f"{r['turn_ms']['p95']} ms  engine-added p95 {r['engine_added_ms']['p95']} ms  "
                f"loop lag p95 {r['loop_lag_ms']['p95']} ms  cpu {r['cpu_pct_of_one_core']}%"
            )

    result = {
        **metadata(
            "load",
            labels={
                "llm": f"scripted-mock, simulated timing (first token {args.ttft_s} s, then a word every 20 ms)",
                "backends": "mock systems in-process (ASGI, no sockets), synthetic latency; they share the CPU",
                "providers": "none (no STT, TTS or LLM provider involved)",
                "process": "one Python process, one asyncio event loop",
            },
            step_s=args.step_s,
            think_s=args.think_s,
        ),
        "steps": results,
    }
    print(f"wrote {save(result, 'load')}")


if __name__ == "__main__":
    asyncio.run(main())
