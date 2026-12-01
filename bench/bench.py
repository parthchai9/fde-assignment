"""Latency bench (ADR-0010), key-free: every pack's eval conversations through the real runtime,
then a failure matrix. Writes bench/results/bench-<time>.json; docs/latency.md is generated from
it by bench/report.py.

What is real and what is mocked:
- Real: the engine and tool loop, tools, rules, number check, gateway (timeouts, retries,
  breaker), action flow, session store, and HTTP calls over loopback to the mock systems.
- Mocked: the LLM (scripted, zero latency: its time is excluded, not estimated) and the backend
  systems (synthetic latency, log-normal around fixed bases, seeded).

Usage: uv run python bench/bench.py [--n 10] [--warmup 2] [--failure-turns 10]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections import defaultdict
from typing import Any

from harness import metadata, percentiles, run_turn, runtime, save, turn_metrics

from servicing import telemetry
from servicing.mocks.faults import FaultProfile
from servicing.runtime.scripted_llm import ScriptedLLM

# Beyond the eval cases: one action submitted end to end (confirmation, code, idempotent write).
EXTRA = [
    (
        "loans",
        "action-prepayment-submit",
        "C001",
        ["Go ahead with a prepayment of ₹50,000", "yes", "123456"],
    ),
]

# Which question exercises each system when it fails.
FAILURES = [
    ("loans", "loans", "C001", "My EMI went up this month. Why?"),
    ("policy", "loans", "C001", "My EMI went up this month. Why?"),
    ("payments", "loans", "C001", "Did any of my EMI payments fail in the last 6 months?"),
    ("crm", "loans", "C001", "Go ahead with a prepayment of ₹50,000"),
    ("cards", "cards", "C001", "Why is my credit card bill higher this month?"),
    ("serviceops", "cards", "C001", "What's the status of my requests?"),
]


async def journeys(n: int, warmup: int, spans: telemetry.SpanBuffer) -> dict[str, Any]:
    out: dict[str, Any] = {}
    all_turns: list[dict] = []
    async with runtime(ScriptedLLM(ttft_s=0), transport="http") as rt:
        cases = [(p.id, c.id, c.customer, c.turns) for p in rt.packs.values() for c in p.evals] + EXTRA
        for pack, case_id, customer, turns in cases:
            measured = []
            for i in range(warmup + n):
                session = await rt.store.create(customer, pack)
                trace_id = ""
                for text in turns:
                    trace_id = await run_turn(rt, session.id, text)
                if i >= warmup:  # the journey's last turn is the one measured; earlier turns set context
                    measured.append(turn_metrics(spans.trace(trace_id)))
            all_turns += measured
            out[f"{pack}/{case_id}"] = {
                "question": turns[-1],
                "turn_ms": percentiles(m["turn_ms"] for m in measured),
                "first_text_ms": percentiles(m["first_text_ms"] for m in measured),
                "backend_calls_per_turn": round(sum(len(m["backend"]) for m in measured) / len(measured), 1),
            }
            print(f"  {pack}/{case_id}: turn p50 {out[f'{pack}/{case_id}']['turn_ms']['p50']} ms")

    by_op: dict[str, list[float]] = defaultdict(list)
    for m in all_turns:
        for call in m["backend"]:
            if call["outcome"] == "ok":
                by_op[f"{call['system']} {call['op']}"].append(call["ms"])
    return {
        "journeys": out,
        "stages": {
            "engine_added_ms": percentiles(m["engine_added_ms"] for m in all_turns),
            "grounding_check_ms": percentiles(m["grounding_check_ms"] for m in all_turns),
            "tool_wall_ms": percentiles(m["tool_wall_ms"] for m in all_turns),
            "llm_ms": percentiles(m["llm_ms"] for m in all_turns),
        },
        "backend_calls": {op: percentiles(v) for op, v in sorted(by_op.items())},
        "grounding_dropped": sum(m["grounding_dropped"] for m in all_turns),
        "turns_measured": len(all_turns),
    }


async def failure(system: str, pack: str, customer: str, question: str, mode: FaultProfile, turns: int, spans) -> dict:
    """Consecutive turns while one system misbehaves, from a healthy start (breaker closed, the
    policy cache warm), as consecutive customers would see during an incident."""
    async with runtime(ScriptedLLM(ttft_s=0), transport="http") as rt:
        warm = await rt.store.create(customer, pack)
        await run_turn(rt, warm.id, question)
        rt.faults.set(system, mode)
        injected = time.perf_counter()
        rows = []
        for _ in range(turns):
            session = await rt.store.create(customer, pack)
            m = turn_metrics(spans.trace(await run_turn(rt, session.id, question)))
            calls = [c for c in m["backend"] if c["system"] == system]
            rows.append(
                {
                    "at_ms": (time.perf_counter() - injected) * 1000,
                    "turn_ms": m["turn_ms"],
                    "first_text_ms": m["first_text_ms"],
                    "outcome": _outcome(m),
                    "retries": sum(1 for c in calls if (c["attempt"] or 1) > 1),
                    "fast_failed": bool(calls) and all(c["outcome"] == "circuit_open" for c in calls),
                    "calls": [c["outcome"] for c in calls],
                }
            )
    opened = next((i for i, r in enumerate(rows) if r["fast_failed"]), None)
    return {
        "system": system,
        "mode": str(mode),
        "question": question,
        "turns": turns,
        "turn_ms": percentiles(r["turn_ms"] for r in rows),
        "outcomes": {k: sum(r["outcome"] == k for r in rows) for k in ("full", "partial", "unavailable")},
        "retries": sum(r["retries"] for r in rows),
        # The breaker has opened once a turn's calls to the system are refused without being sent.
        "breaker_open_from_turn": None if opened is None else opened + 1,
        "breaker_open_after_ms": None if opened is None else round(rows[opened]["at_ms"], 1),
        "fast_fail_turn_ms": percentiles(r["turn_ms"] for r in rows if r["fast_failed"]),
        "degraded_turn_ms": percentiles(r["turn_ms"] for r in rows if not r["fast_failed"]),
        "per_turn": rows,
    }


def _outcome(m: dict) -> str:
    statuses = {t["status"] for t in m["tools"]}
    if not statuses or statuses == {"ok"}:
        return "full"
    return "unavailable" if statuses == {"unavailable"} else "partial"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=10, help="measured runs per journey")
    parser.add_argument("--warmup", type=int, default=2, help="unmeasured runs per journey first")
    parser.add_argument("--failure-turns", type=int, default=10, help="turns per failure scenario")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    spans = telemetry.setup()

    print("journeys (normal conditions)")
    normal = await journeys(args.n, args.warmup, spans)
    print("failure matrix")
    failures = []
    for system, pack, customer, question in FAILURES:
        for mode in (FaultProfile.DOWN, FaultProfile.SLOW, FaultProfile.FLAKY):
            spans.clear()
            f = await failure(system, pack, customer, question, mode, args.failure_turns, spans)
            failures.append(f)
            print(f"  {system} {mode}: {f['outcomes']} breaker from turn {f['breaker_open_from_turn']}")

    result = {
        **metadata(
            "bench",
            labels={
                "llm": "scripted-mock with zero latency: model time is excluded, not measured",
                "backends": "mock systems over loopback HTTP in the same process; synthetic latency "
                "(log-normal around fixed bases, sigma 0.3, capped at 3x, seeded)",
                "providers": "none (no STT, TTS or LLM provider involved)",
            },
            n=args.n,
            warmup=args.warmup,
            failure_turns=args.failure_turns,
        ),
        **normal,
        "failures": failures,
    }
    print(f"wrote {save(result, 'bench')}")


if __name__ == "__main__":
    asyncio.run(main())
