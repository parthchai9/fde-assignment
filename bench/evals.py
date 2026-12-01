"""Run every workflow pack's eval set and report tool selection, figures and grounding (ADR-0005).

Usage: uv run python bench/evals.py                 scripted LLM, key-free: proves the harness only
       uv run --env-file .env python bench/evals.py --llm gemini [--pause-s 4] [--save]
With a real model this measures tool-selection accuracy, figures and number-check violations,
plus per-case turn time. --save writes bench/results/evals-<time>.json for docs/latency.md.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from harness import metadata, percentiles, save

from servicing import assembly
from servicing.packs.evals import run_evals
from servicing.packs.loader import load_default_packs
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.settings import Settings


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", choices=["scripted", "gemini"], default="scripted")
    parser.add_argument("--pause-s", type=float, default=0.0, help="pause between cases (provider rate limits)")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    settings = Settings(llm=args.llm)  # reads .env for the model and its key
    llm = ScriptedLLM(ttft_s=0) if args.llm == "scripted" else assembly.make_llm(settings)
    results = await run_evals(llm, load_default_packs(settings.packs_dir), pause_s=args.pause_s)
    for r in results:
        mark = "ok  " if r.ok else "FAIL"
        print(f"{mark} {r.pack}/{r.case.id}: tools={','.join(r.tools) or '-'} turn {r.turn_ms:.0f} ms")
        if not r.tools_ok:
            print(f"       expected tools {','.join(r.case.expect_tools)}")
        for f in r.missing_figures:
            print(f"       missing figure {f}")
        for v in r.violations:
            print(f"       grounding violation: {v}")
        if not r.ok:
            print(f"       reply: {r.reply}")
    n = len(results)
    summary = {
        "cases": n,
        "tool_selection_ok": sum(r.tools_ok for r in results),
        "figures_ok": sum(not r.missing_figures for r in results),
        "grounding_violations": sum(len(r.violations) for r in results),
        "all_ok": sum(r.ok for r in results),
    }
    print(
        f"\nllm={llm.label} cases={n} tool_selection={summary['tool_selection_ok']}/{n} "
        f"figures={summary['figures_ok']}/{n} grounding_violations={summary['grounding_violations']}"
    )
    if args.save:
        result = {
            **metadata(
                "evals",
                labels={
                    "llm": f"{llm.label} ({'scripted stand-in' if args.llm == 'scripted' else 'real model, hosted'})",
                    "backends": "mock systems in-process (ASGI), zero latency: turn time here is mostly model time",
                },
                pause_s=args.pause_s,
            ),
            **summary,
            "turn_ms": percentiles(r.turn_ms for r in results),
            "first_text_ms": percentiles(r.first_text_ms for r in results),
            "cases_detail": [
                {
                    "case": f"{r.pack}/{r.case.id}",
                    "ok": r.ok,
                    "tools": r.tools,
                    "expected_tools": r.case.expect_tools,
                    "missing_figures": r.missing_figures,
                    "violations": r.violations,
                    "turn_ms": r.turn_ms,
                    "first_text_ms": r.first_text_ms,
                    "reply": r.reply,
                }
                for r in results
            ],
        }
        print(f"wrote {save(result, 'evals')}")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
